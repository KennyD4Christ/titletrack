"""The site plan API: who may do what, what each role can see, uploads, activation, and the image response.

Everything here runs on SQLite and PostgreSQL alike: the row-lock behaviour is tested where it lives, in
tracker/test_site_plan_postgres.py. The first classes use force_authenticate, like the other API tests;
SessionPathTests uses a real session with CSRF enforced, because that is the path a browser takes and the one on
which DRF reads (parses) the upload during authentication."""
import io
import os
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import SimpleTestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from PIL import Image
from rest_framework.parsers import MultiPartParser
from rest_framework.routers import SimpleRouter
from rest_framework.test import APIClient
from rest_framework.throttling import ScopedRateThrottle

from api.permissions import ALL_ROLES, MANAGER, MATRIX, MD
from api.tests.inventory_fixtures import InventoryApiBase
from api.views.site_plan import MULTIPART_OVERHEAD, SitePlanViewSet
from tracker import site_plan_services as sps
from tracker.models import SitePlan, SitePlanEvent, SitePlanImage
from tracker.site_plan_samples import make_jpeg, make_png
from tracker.site_plan_storage import store_for

MANAGERS = {MD, MANAGER}
PUBLIC_KEYS = {"id", "estate", "version", "status", "is_active", "width", "height", "activated_at", "mapped_count"}
MANAGER_KEYS = PUBLIC_KEYS | {"note", "original_filename", "content_type", "byte_size", "uploaded_at",
                              "uploaded_by_name"}


def noisy_png(side=300):
    """An incompressible picture: about side*side*3 bytes, however it is stored."""
    out = io.BytesIO()
    Image.frombytes("RGB", (side, side), os.urandom(side * side * 3)).save(out, "PNG")
    return out.getvalue()


class MatrixAndRoutingTests(SimpleTestCase):
    def test_the_two_actions(self):
        self.assertEqual(MATRIX["view_site_plan"], ALL_ROLES)
        self.assertEqual(MATRIX["manage_site_plan"], MANAGERS)
        self.assertEqual(MATRIX["view_site_plan"], MATRIX["view_plot_board"])          # same audience, separate action
        self.assertIn("manage_inventory", MATRIX)                                       # and not implied by it

    def test_every_routed_action_is_mapped_and_nothing_else(self):
        router = SimpleRouter()
        router.register("x", SitePlanViewSet, basename="x")
        routed = set()
        for route in router.urls:
            callback = getattr(route, "callback", None)
            if getattr(callback, "cls", None) is SitePlanViewSet:
                routed.update(callback.actions.values())
        self.assertEqual(routed, set(SitePlanViewSet.required_actions))
        mapping = SitePlanViewSet.required_actions
        self.assertEqual({a for a, need in mapping.items() if need == "view_site_plan"},
                         {"list", "retrieve", "image", "regions"})
        self.assertEqual({a for a, need in mapping.items() if need == "manage_site_plan"},
                         {"create", "activate", "create_region", "edit_region", "remove_region", "reassign_region"})

    def test_the_routes_are_registered_where_the_front_end_expects_them(self):
        self.assertEqual(reverse("site-plan-list"), "/api/site-plans/")
        self.assertEqual(reverse("site-plan-detail", args=[5]), "/api/site-plans/5/")
        self.assertEqual(reverse("site-plan-image", args=[5]), "/api/site-plans/5/image/")
        self.assertEqual(reverse("site-plan-activate", args=[5]), "/api/site-plans/5/activate/")


class SitePlanApiBase(InventoryApiBase):
    def setUp(self):
        super().setUp()
        cache.clear()                                      # the upload throttle counts in the cache

    def make(self, tag=1, estate=None, actor=None, company=None, **kwargs):
        return sps.upload_site_plan(company or self.a, actor or self.md, estate=estate or self.estate,
                                    data=make_png(tag=tag), **kwargs).plan

    def post_upload(self, data=None, estate=None, name="plan.png", mime="image/png", note=None, client=None):
        body = {"estate": (estate or self.estate).pk, "image": SimpleUploadedFile(name, data or make_png(tag=1), mime)}
        if note is not None:
            body["note"] = note
        return (client or self.client).post(reverse("site-plan-list"), body, format="multipart")

    def list_url(self, estate=None):
        return reverse("site-plan-list") + f"?estate={(estate or self.estate).pk}"

    def activate(self, plan, expected):
        return self.client.post(reverse("site-plan-activate", args=[plan.pk]),
                                {"expected_active_id": expected}, format="json")

    def state(self):
        return (SitePlan.objects.count(), SitePlanImage.objects.count(), SitePlanEvent.objects.count(),
                list(SitePlan.objects.order_by("pk").values_list("pk", "is_active")))


class RoleTests(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.p1 = self.make(1)                              # the active plan
        self.p2 = self.make(2)                              # a draft

    def writes(self):
        """(name, a request that would succeed for a manager, an invalid one that reaches validation)."""
        valid_upload = lambda: self.post_upload(make_png(tag=9))                                   # noqa: E731
        invalid_upload = lambda: self.client.post(reverse("site-plan-list"), {"estate": self.estate.pk},   # noqa: E731
                                                  format="multipart")
        return [
            ("upload", valid_upload, invalid_upload),
            ("activate", lambda: self.activate(self.p2, self.p1.pk),
             lambda: self.client.post(reverse("site-plan-activate", args=[self.p2.pk]), {}, format="json")),
        ]

    def test_every_role_can_read_the_active_plan(self):
        for role in sorted(ALL_ROLES):
            self.login(role)
            self.assertEqual(self.client.get(self.list_url()).status_code, 200, role)
            self.assertEqual(self.client.get(reverse("site-plan-detail", args=[self.p1.pk])).status_code, 200, role)
            self.assertEqual(self.client.get(reverse("site-plan-image", args=[self.p1.pk])).status_code, 200, role)

    def test_roles_that_may_not_manage_are_refused_with_a_valid_request_and_nothing_changes(self):
        for role in sorted(ALL_ROLES - MANAGERS):
            self.login(role)
            for name, valid, _ in self.writes():
                before = self.state()
                self.assertEqual(valid().status_code, 403, f"{role} {name}")
                self.assertEqual(self.state(), before, f"{role} {name} changed something")

    def test_managing_roles_get_past_the_permission_check(self):
        for role in sorted(MANAGERS):
            self.login(role)
            for name, _, invalid in self.writes():
                self.assertEqual(invalid().status_code, 400, f"{role} {name}")

    def test_both_managing_roles_can_really_upload_and_activate(self):
        for role, tag in (("md", 11), ("manager", 12)):
            self.login(role)
            self.assertEqual(self.post_upload(make_png(tag=tag)).status_code, 201, role)
            self.assertEqual(SitePlanEvent.objects.filter(action="plan_uploaded").latest("id").actor,
                             self.users[role])
        self.assertEqual(self.activate(self.p2, self.p1.pk).status_code, 200)

    def test_anonymous_callers_are_refused_everywhere(self):
        urls = [self.list_url(), reverse("site-plan-detail", args=[self.p1.pk]),
                reverse("site-plan-image", args=[self.p1.pk])]
        for url in urls:
            self.assertIn(self.client.get(url).status_code, (401, 403), url)
        before = self.state()
        self.assertIn(self.post_upload().status_code, (401, 403))
        self.assertIn(self.activate(self.p2, self.p1.pk).status_code, (401, 403))
        self.assertEqual(self.state(), before)

    def test_a_user_with_no_company_is_refused_everywhere(self):
        self.client.force_authenticate(self.no_company)
        before = self.state()
        for url in (self.list_url(), reverse("site-plan-detail", args=[self.p1.pk]),
                    reverse("site-plan-image", args=[self.p1.pk])):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(self.post_upload().status_code, 403)
        self.assertEqual(self.activate(self.p2, self.p1.pk).status_code, 403)
        self.assertEqual(self.state(), before)

    def test_other_methods_are_not_allowed(self):
        self.login("md")
        detail = reverse("site-plan-detail", args=[self.p1.pk])
        for method in ("put", "patch", "delete"):
            self.assertEqual(getattr(self.client, method)(detail, {}, format="json").status_code, 405, method)
        self.assertEqual(self.client.delete(reverse("site-plan-list")).status_code, 405)
        self.assertEqual(SitePlan.objects.count(), 2)


class CompanyIsolationTests(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.mine = self.make(1)
        self.draft = self.make(2)
        self.theirs = self.make(1, estate=self.estate_b, actor=self.user_b, company=self.b)

    def test_another_companys_records_do_not_exist_for_this_user(self):
        self.client.force_authenticate(self.user_b)
        before = self.state()
        self.assertEqual(self.client.get(self.list_url(self.estate)).status_code, 404)           # A's estate
        for plan in (self.mine, self.draft):
            self.assertEqual(self.client.get(reverse("site-plan-detail", args=[plan.pk])).status_code, 404)
            self.assertEqual(self.client.get(reverse("site-plan-image", args=[plan.pk])).status_code, 404)
        self.assertEqual(self.activate(self.draft, self.mine.pk).status_code, 404)
        self.assertEqual(self.post_upload(estate=self.estate).status_code, 400)     # A's estate is not a valid choice
        self.assertEqual(self.state(), before)

    def test_each_company_sees_only_its_own_plans(self):
        self.login("md")
        ids = {row["id"] for row in self.client.get(self.list_url()).data["plans"]}
        self.assertEqual(ids, {self.mine.pk, self.draft.pk})
        self.client.force_authenticate(self.user_b)
        ids = {row["id"] for row in self.client.get(self.list_url(self.estate_b)).data["plans"]}
        self.assertEqual(ids, {self.theirs.pk})


class VisibilityAndPrivacyTests(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.v1, self.v2, self.v3 = self.make(1), self.make(2), self.make(3)
        sps.activate_site_plan(self.v2, self.md, expected_active_id=self.v1.pk)
        # v1 is now retired, v2 active, v3 a draft. And there is a sale with a buyer, a price and a payment.
        self.sell(self.plot("A1"), price=987654, paid=123456)

    def test_viewers_see_only_the_active_plan(self):
        for role in sorted(ALL_ROLES - MANAGERS):
            self.login(role)
            rows = self.client.get(self.list_url()).data["plans"]
            self.assertEqual([row["id"] for row in rows], [self.v2.pk], role)
            self.assertEqual(self.client.get(reverse("site-plan-detail", args=[self.v2.pk])).status_code, 200)
            for hidden in (self.v1, self.v3):
                self.assertEqual(self.client.get(reverse("site-plan-detail", args=[hidden.pk])).status_code, 404, role)
                self.assertEqual(self.client.get(reverse("site-plan-image", args=[hidden.pk])).status_code, 404, role)

    def test_managers_see_every_version_newest_first_and_can_open_every_image(self):
        for role in sorted(MANAGERS):
            self.login(role)
            rows = self.client.get(self.list_url()).data["plans"]
            self.assertEqual([(r["version"], r["status"]) for r in rows],
                             [(3, "draft"), (2, "active"), (1, "retired")], role)
            for plan in (self.v1, self.v2, self.v3):
                self.assertEqual(self.client.get(reverse("site-plan-image", args=[plan.pk])).status_code, 200)

    def test_the_exact_keys_each_role_receives(self):
        for role in sorted(ALL_ROLES):
            self.login(role)
            body = self.client.get(self.list_url()).data
            expected = MANAGER_KEYS if role in MANAGERS else PUBLIC_KEYS
            self.assertEqual(set(body), {"estate", "plans", "limits"} if role in MANAGERS else {"estate", "plans"}, role)
            for row in body["plans"]:
                self.assertEqual(set(row), expected, role)
            detail = self.client.get(reverse("site-plan-detail", args=[self.v2.pk])).data
            self.assertEqual(set(detail), expected, role)
            self.assertEqual(set(body["estate"]), {"id", "name", "location"})

    def test_no_buyer_money_or_image_internals_in_any_response(self):
        forbidden = ["987654", "123456", "Ada Obi", "0801", "ada@x.test", "sha256", "buyer", "price", "amount_paid",
                     self.v2.sha256, self.v1.sha256]
        for role in sorted(ALL_ROLES):
            self.login(role)
            for url in (self.list_url(), reverse("site-plan-detail", args=[self.v2.pk])):
                text = self.client.get(url).content.decode()
                for needle in forbidden:
                    self.assertNotIn(needle, text, f"{role} {url}")

    def test_limits_are_for_managers_only_and_match_the_settings(self):
        self.login("md")
        limits = self.client.get(self.list_url()).data["limits"]
        self.assertEqual(limits, {"max_versions": 10, "versions_used": 3, "max_upload_bytes": 5 * 1024 * 1024,
                                  "max_pixels": 12_000_000, "max_dimension": 6000, "min_dimension": 300})
        with override_settings(SITE_PLAN_MAX_VERSIONS_PER_ESTATE=4, SITE_PLAN_MAX_UPLOAD_BYTES=1234):
            limits = self.client.get(self.list_url()).data["limits"]
        self.assertEqual((limits["max_versions"], limits["max_upload_bytes"]), (4, 1234))

    def test_reads_are_not_cacheable_by_shared_caches(self):
        self.login("sales")
        self.assertEqual(self.client.get(self.list_url())["Cache-Control"], "private, no-cache")
        self.assertEqual(self.client.get(reverse("site-plan-detail", args=[self.v2.pk]))["Cache-Control"],
                         "private, no-cache")

    def test_the_estate_parameter_is_validated_like_the_plot_boards(self):
        self.login("viewer")
        base = reverse("site-plan-list")
        self.assertEqual(self.client.get(base).status_code, 400)
        self.assertEqual(self.client.get(base + "?estate=abc").status_code, 400)
        self.assertEqual(self.client.get(base + "?estate=" + "9" * 19).status_code, 400)
        self.assertEqual(self.client.get(base + "?estate=999999").status_code, 404)

    def test_an_estate_with_no_plan_has_an_empty_list_not_an_error(self):
        self.client.force_authenticate(self.user_b)
        response = self.client.get(self.list_url(self.estate_b))
        self.assertEqual((response.status_code, response.data["plans"]), (200, []))


class UploadApiTests(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.login("md")

    def test_the_first_upload_is_active_and_the_next_is_a_draft(self):
        first = self.post_upload(make_png(tag=1), note="  Survey  2026 ")
        self.assertEqual(first.status_code, 201, first.content)
        self.assertEqual(set(first.data), {"plan", "activated"})
        self.assertTrue(first.data["activated"])
        self.assertEqual(set(first.data["plan"]), MANAGER_KEYS)
        self.assertEqual((first.data["plan"]["version"], first.data["plan"]["status"], first.data["plan"]["note"],
                          first.data["plan"]["original_filename"], first.data["plan"]["uploaded_by_name"]),
                         (1, "active", "Survey 2026", "plan.png", "md_a"))
        second = self.post_upload(make_png(tag=2))
        self.assertEqual((second.status_code, second.data["activated"], second.data["plan"]["status"]),
                         (201, False, "draft"))
        event = SitePlanEvent.objects.filter(action="plan_uploaded").latest("id")
        self.assertEqual((event.actor, event.actor_username, event.plan_version), (self.md, "md_a", 2))

    def test_a_jpeg_stays_a_jpeg(self):
        response = self.post_upload(make_jpeg(tag=3), name="scan.jpg", mime="image/jpeg")
        self.assertEqual((response.status_code, response.data["plan"]["content_type"]), (201, "image/jpeg"))

    def test_the_content_type_the_browser_claims_is_not_trusted(self):
        response = self.post_upload(make_png(tag=4), name="plan.exe", mime="application/x-msdownload")
        self.assertEqual((response.status_code, response.data["plan"]["content_type"]), (201, "image/png"))
        response = self.post_upload(b"MZ not an image", name="plan.png", mime="image/png")
        self.assertEqual(response.status_code, 400)

    def test_it_must_be_a_multipart_upload(self):
        response = self.client.post(reverse("site-plan-list"), {"estate": self.estate.pk}, format="json")
        self.assertEqual(response.status_code, 415)

    def test_missing_and_invalid_input(self):
        url = reverse("site-plan-list")
        self.assertIn("image", self.client.post(url, {"estate": self.estate.pk}, format="multipart").data)
        image = SimpleUploadedFile("p.png", make_png(), "image/png")
        self.assertIn("estate", self.client.post(url, {"image": image}, format="multipart").data)
        image = SimpleUploadedFile("p.png", make_png(), "image/png")
        self.assertIn("estate", self.client.post(url, {"estate": 999999, "image": image}, format="multipart").data)
        empty = SimpleUploadedFile("p.png", b"", "image/png")
        self.assertIn("image", self.client.post(url, {"estate": self.estate.pk, "image": empty},
                                                format="multipart").data)
        self.assertEqual(SitePlan.objects.count(), 0)

    def test_an_unusable_image_is_a_400_with_the_reason_and_stores_nothing(self):
        response = self.post_upload(b"just some text, not a picture")
        self.assertEqual(response.status_code, 400)
        self.assertIn("not a PNG or JPEG", response.data["detail"])
        self.assertEqual(self.state()[:3], (0, 0, 0))

    @override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=500)
    def test_a_file_over_the_limit_but_inside_the_multipart_allowance_is_a_400(self):
        response = self.post_upload(make_png(tag=1))
        self.assertEqual(response.status_code, 400)
        self.assertIn("over the", response.data["detail"])

    @override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=500)
    def test_an_oversize_upload_is_refused_on_its_declared_size_before_it_is_parsed(self):
        big = noisy_png(300)
        self.assertGreater(len(big), 500 + MULTIPART_OVERHEAD)
        with mock.patch.object(MultiPartParser, "parse", side_effect=AssertionError("the body was parsed")):
            response = self.post_upload(big)
        self.assertEqual(response.status_code, 413)
        self.assertIn("limit", response.data["detail"])
        self.assertEqual(self.state()[:3], (0, 0, 0))

    def test_an_upload_that_does_not_declare_its_size_is_a_clear_411_not_a_misleading_400(self):
        from rest_framework.test import APIRequestFactory, force_authenticate
        request = APIRequestFactory().post(
            "/api/site-plans/", {"estate": self.estate.pk, "image": SimpleUploadedFile("p.png", make_png(), "image/png")},
            format="multipart")
        del request.META["CONTENT_LENGTH"]                   # what a chunked upload looks like to Django
        force_authenticate(request, self.md)
        with mock.patch.object(MultiPartParser, "parse", side_effect=AssertionError("the body was parsed")):
            response = SitePlanViewSet.as_view({"post": "create"})(request)
        self.assertEqual(response.status_code, 411)
        self.assertIn("did not say how large", response.data["detail"])
        self.assertEqual(SitePlan.objects.count(), 0)

    def test_the_same_image_twice_is_a_409_that_names_the_existing_version(self):
        self.assertEqual(self.post_upload(make_png(tag=5)).status_code, 201)
        response = self.post_upload(make_png(tag=5))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["existing_plan"], {"id": SitePlan.objects.get().pk, "version": 1})
        self.assertEqual(SitePlan.objects.count(), 1)

    @override_settings(SITE_PLAN_MAX_VERSIONS_PER_ESTATE=2)
    def test_the_version_cap_is_a_409_in_plain_words(self):
        self.post_upload(make_png(tag=1)), self.post_upload(make_png(tag=2))
        response = self.post_upload(make_png(tag=3))
        self.assertEqual((response.status_code, response.data["limit"]), (409, 2))
        self.assertIn("2 site plan versions", response.data["detail"])
        self.assertNotIn("SITE_PLAN", response.data["detail"])               # no configuration names for tenants
        self.assertEqual(SitePlan.objects.count(), 2)

    @override_settings(SITE_PLAN_MAX_TOTAL_BYTES=1)
    def test_the_storage_budget_is_a_409_that_reveals_no_totals(self):
        response = self.post_upload(make_png(tag=1))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(set(response.data), {"detail"})
        detail = response.data["detail"]
        self.assertNotIn("SITE_PLAN", detail)
        self.assertFalse(any(ch.isdigit() for ch in detail), detail)         # the budget is shared by every company
        self.assertEqual(SitePlan.objects.count(), 0)

    def test_the_upload_throttle_is_per_user_and_only_on_uploads(self):
        with mock.patch.object(ScopedRateThrottle, "THROTTLE_RATES", {"site_plan_upload": "2/hour"}):
            self.assertEqual(self.post_upload(make_png(tag=1)).status_code, 201)
            self.assertEqual(self.post_upload(make_png(tag=2)).status_code, 201)
            third = self.post_upload(make_png(tag=3))
            self.assertEqual(third.status_code, 429)
            self.assertEqual(SitePlan.objects.count(), 2)
            self.assertEqual(self.client.get(self.list_url()).status_code, 200)               # reads are not throttled
            plan = SitePlan.objects.get(version=2)
            self.assertEqual(self.activate(plan, SitePlan.objects.get(version=1).pk).status_code, 200)
            self.login("manager")                                                              # another user: own count
            self.assertEqual(self.post_upload(make_png(tag=4)).status_code, 201)


class ActivateApiTests(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.p1, self.p2, self.p3 = self.make(1), self.make(2), self.make(3)
        self.login("md")

    def test_activation_replaces_the_active_plan(self):
        response = self.activate(self.p2, self.p1.pk)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(set(response.data), {"plan", "changed", "previous"})
        self.assertEqual((response.data["changed"], response.data["plan"]["status"], response.data["previous"]),
                         (True, "active", {"id": self.p1.pk, "version": 1}))
        self.assertEqual(set(response.data["plan"]), MANAGER_KEYS)
        statuses = {p.version: p.status for p in SitePlan.objects.all()}
        self.assertEqual(statuses, {1: "retired", 2: "active", 3: "draft"})
        self.assertTrue(SitePlanEvent.objects.filter(action="plan_activated", plan_version=2).exists())

    def test_activating_the_active_plan_changes_nothing(self):
        events = SitePlanEvent.objects.count()
        response = self.activate(self.p1, None)
        self.assertEqual((response.status_code, response.data["changed"], response.data["previous"]),
                         (200, False, None))
        self.assertEqual(SitePlanEvent.objects.count(), events)

    def test_a_stale_expectation_is_a_409_that_says_what_is_active(self):
        response = self.activate(self.p2, None)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["active_plan"], {"id": self.p1.pk, "version": 1})
        self.assertIn("changed", response.data["detail"])
        self.assertTrue(SitePlan.objects.get(pk=self.p1.pk).is_active)
        self.assertEqual(self.activate(self.p3, self.p2.pk).status_code, 409)

    def test_a_retired_plan_can_be_activated_again(self):
        self.activate(self.p2, self.p1.pk)
        response = self.activate(self.p1, self.p2.pk)
        self.assertEqual((response.status_code, response.data["plan"]["status"]), (200, "active"))

    def test_the_expectation_must_be_sent_and_be_an_id_or_null(self):
        url = reverse("site-plan-activate", args=[self.p2.pk])
        self.assertIn("expected_active_id", self.client.post(url, {}, format="json").data)
        for bad in ("abc", True, 1.5, [1]):
            response = self.client.post(url, {"expected_active_id": bad}, format="json")
            self.assertEqual(response.status_code, 400, bad)
        self.assertEqual(self.state()[3], [(self.p1.pk, True), (self.p2.pk, False), (self.p3.pk, False)])

    def test_a_numeric_string_is_accepted_as_the_id(self):
        response = self.activate(self.p2, str(self.p1.pk))
        self.assertEqual(response.status_code, 200)


class ImageDeliveryTests(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.plan = self.make(1)
        self.url = reverse("site-plan-image", args=[self.plan.pk])
        self.etag = f'"{self.plan.sha256}"'
        self.login("viewer")

    def test_the_bytes_and_the_headers(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, store_for("database").read(self.plan))
        self.assertEqual(response["Content-Type"], "image/png")
        self.assertEqual(response["Content-Length"], str(self.plan.byte_size))
        self.assertEqual(response["ETag"], self.etag)
        self.assertEqual(response["Cache-Control"], "private, no-cache")
        self.assertIn("Cookie", response["Vary"])
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertEqual(response["Content-Security-Policy"], "default-src 'none'; sandbox")
        self.assertEqual(response["Content-Disposition"], 'inline; filename="site-plan-v1.png"')
        picture = Image.open(io.BytesIO(response.content))
        self.assertEqual((picture.format, picture.size), ("PNG", (self.plan.width, self.plan.height)))

    def test_a_jpeg_is_served_as_a_jpeg(self):
        plan = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_jpeg(tag=7)).plan
        self.login("md")                                          # it is a draft, which a viewer cannot see
        response = self.client.get(reverse("site-plan-image", args=[plan.pk]))
        self.assertEqual((response["Content-Type"], response["Content-Disposition"]),
                         ("image/jpeg", 'inline; filename="site-plan-v2.jpg"'))

    def test_the_users_file_name_never_reaches_a_header(self):
        plan = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png(tag=8),
                                    filename='evil"\r\nX-Injected: 1.png').plan
        self.login("md")                                          # it is a draft, which a viewer cannot see
        response = self.client.get(reverse("site-plan-image", args=[plan.pk]))
        self.assertNotIn("evil", response["Content-Disposition"])
        self.assertFalse(response.has_header("X-Injected"))

    def test_if_none_match_gives_a_304_with_no_body_and_no_image_read(self):
        for header in (self.etag, "W/" + self.etag, f'"nope", {self.etag}', "*"):
            with self.subTest(header=header), CaptureQueriesContext(connection) as queries:
                response = self.client.get(self.url, HTTP_IF_NONE_MATCH=header)
                self.assertEqual(response.status_code, 304)
                self.assertEqual(response.content, b"")
                self.assertEqual(response["ETag"], self.etag)
                self.assertEqual(response["Cache-Control"], "private, no-cache")
                self.assertIn("Cookie", response["Vary"])
                self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertFalse([q for q in queries.captured_queries if "tracker_siteplanimage" in q["sql"]],
                             "the 304 path must not touch the bytes")

    def test_a_different_etag_gets_the_image(self):
        response = self.client.get(self.url, HTTP_IF_NONE_MATCH='"0123456789"')
        self.assertEqual((response.status_code, len(response.content)), (200, self.plan.byte_size))

    def test_the_bytes_are_read_once_and_only_for_a_200(self):
        with CaptureQueriesContext(connection) as queries:
            self.assertEqual(self.client.get(self.url).status_code, 200)
        image_queries = [q["sql"] for q in queries.captured_queries if "tracker_siteplanimage" in q["sql"]]
        self.assertEqual(len(image_queries), 1)
        plan_queries = [q["sql"] for q in queries.captured_queries if 'FROM "tracker_siteplan"' in q["sql"]]
        self.assertTrue(plan_queries)
        self.assertFalse([sql for sql in plan_queries if "tracker_siteplanimage" in sql])     # never joined in

    def test_head_has_the_headers_and_no_body(self):
        response = self.client.head(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual((response["ETag"], response["Content-Length"]), (self.etag, str(self.plan.byte_size)))

    def test_a_client_that_asks_only_for_an_image_is_not_refused(self):
        self.assertEqual(self.client.get(self.url, HTTP_ACCEPT="image/png").status_code, 200)
        self.assertEqual(self.client.get(self.url, HTTP_ACCEPT="image/avif,image/webp,*/*;q=0.8").status_code, 200)
        missing = self.client.get(reverse("site-plan-image", args=[999999]), HTTP_ACCEPT="image/png")
        self.assertEqual(missing.status_code, 404)
        self.assertIn("detail", missing.json())                                  # errors are still JSON

    def test_each_version_has_its_own_etag(self):
        other = self.make(2)
        self.assertNotEqual(self.client.get(reverse("site-plan-image", args=[other.pk])).status_code, 200)  # draft: 404
        self.login("md")
        self.assertNotEqual(self.client.get(reverse("site-plan-image", args=[other.pk]))["ETag"], self.etag)

    def test_missing_bytes_are_a_404_not_a_crash(self):
        SitePlanImage.objects.all().delete()                                      # a queryset delete, as a repair job might
        with self.assertLogs("api.views.site_plan", "ERROR"):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 404)


class SessionPathTests(InventoryApiBase):
    """A real session with CSRF enforced: how a browser calls the API. DRF's session authentication reads the POST
    body for its CSRF check, which parses an upload, so this is where the early size check matters."""

    TOKEN = "a" * 32

    def setUp(self):
        super().setUp()
        cache.clear()
        self.browser = APIClient(enforce_csrf_checks=True)

    def sign_in(self, role):
        self.assertTrue(self.browser.login(username=f"{role}_a", password="x"))
        self.browser.cookies["csrftoken"] = self.TOKEN

    def upload(self, data, csrf=True, **kwargs):
        extra = {"HTTP_X_CSRFTOKEN": self.TOKEN} if csrf else {}
        body = {"estate": self.estate.pk, "image": SimpleUploadedFile("plan.png", data, "image/png")}
        return self.browser.post(reverse("site-plan-list"), body, format="multipart", **extra, **kwargs)

    def test_a_manager_can_upload_with_a_session_and_a_csrf_token(self):
        self.sign_in("manager")
        response = self.upload(make_png(tag=1))
        self.assertEqual((response.status_code, response.data["activated"]), (201, True))

    def test_without_the_csrf_token_nothing_is_stored(self):
        self.sign_in("manager")
        self.assertEqual(self.upload(make_png(tag=1), csrf=False).status_code, 403)
        self.assertEqual(SitePlan.objects.count(), 0)

    @override_settings(SITE_PLAN_MAX_UPLOAD_BYTES=500)
    def test_an_oversize_upload_is_refused_before_the_session_authentication_parses_it(self):
        self.sign_in("viewer")                                # not even allowed to upload: still refused on size first
        with mock.patch.object(MultiPartParser, "parse", side_effect=AssertionError("the body was parsed")):
            response = self.upload(noisy_png(300))
        self.assertEqual(response.status_code, 413)

    def test_a_viewer_with_a_normal_upload_is_refused_by_permission_and_nothing_is_stored(self):
        self.sign_in("viewer")
        self.assertEqual(self.upload(make_png(tag=1)).status_code, 403)
        self.assertEqual(SitePlan.objects.count(), 0)

    def test_activation_works_through_the_session_path(self):
        p1 = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png(tag=1)).plan
        p2 = sps.upload_site_plan(self.a, self.md, estate=self.estate, data=make_png(tag=2)).plan
        self.sign_in("md")
        response = self.browser.post(reverse("site-plan-activate", args=[p2.pk]), {"expected_active_id": p1.pk},
                                     format="json", HTTP_X_CSRFTOKEN=self.TOKEN)
        self.assertEqual((response.status_code, response.data["changed"]), (200, True))
