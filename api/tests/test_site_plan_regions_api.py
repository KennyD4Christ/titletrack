"""The plot outline API: who may do what, who sees what, and every conflict a second person can cause."""
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from rest_framework.test import APIClient

from api.permissions import ALL_ROLES, MANAGER, MD
from api.tests.test_site_plan_api import SitePlanApiBase
from tracker import inventory_services as inv
from tracker import site_plan_region_services as rs
from tracker import site_plan_services as sps
from tracker.models import SitePlanEvent, SitePlanRegion
from tracker.site_plan_samples import make_png

MANAGERS = {MD, MANAGER}
REGION_KEYS = {"id", "plot", "plot_number", "points", "revision"}


def square(x=0.1, y=0.1, size=0.2):
    r = lambda v: round(v, 6)                                               # noqa: E731
    return [[r(x), r(y)], [r(x + size), r(y)], [r(x + size), r(y + size)], [r(x), r(y + size)]]


class RegionApiBase(SitePlanApiBase):
    def setUp(self):
        super().setUp()
        self.active = self.make(1)
        self.draft = self.make(2)
        self.p1, self.p2, self.p3 = self.plot("A1"), self.plot("A2"), self.plot("A3")

    def outline(self, plot=None, plan=None, points=None, actor=None):
        return rs.create_region(plan or self.active, actor or self.md, plot=plot or self.p1, points=points or square())

    def list_url(self, plan=None):
        return reverse("site-plan-regions", args=[(plan or self.active).pk])

    def one_url(self, region, plan=None, name="site-plan-edit-region"):
        return reverse(name, args=[(plan or self.active).pk, region.pk])

    def post_create(self, plot=None, points=None, plan=None, client=None):
        return (client or self.client).post(self.list_url(plan), {"plot": (plot or self.p1).pk, "points": points or square()}, format="json")

    def patch(self, region, points, revision, plan=None):
        return self.client.patch(self.one_url(region, plan), {"points": points, "expected_revision": revision}, format="json")

    def remove(self, region, revision, plan=None):
        return self.client.post(self.one_url(region, plan, "site-plan-remove-region"), {"expected_revision": revision}, format="json")

    def reassign(self, region, plot, revision, plan=None):
        return self.client.post(self.one_url(region, plan, "site-plan-reassign-region"), {"plot": plot.pk, "expected_revision": revision}, format="json")

    def state(self):
        return list(SitePlanRegion.objects.order_by("pk").values_list("pk", "plot_id", "revision", "points")), SitePlanEvent.objects.count()


class ReadTests(RegionApiBase):
    def setUp(self):
        super().setUp()
        self.r1 = self.outline(self.p1)
        self.r2 = self.outline(self.p2, points=square(0.5, 0.5))

    def test_every_role_sees_the_outlines_of_the_active_plan_with_exactly_these_keys(self):
        for role in sorted(ALL_ROLES):
            self.login(role)
            response = self.client.get(self.list_url())
            self.assertEqual(response.status_code, 200, role)
            self.assertEqual(response["Cache-Control"], "private, no-cache")
            self.assertEqual(set(response.data), {"site_plan", "regions", "editable"} if role in MANAGERS else {"site_plan", "regions"}, role)
            self.assertEqual([set(r) for r in response.data["regions"]], [REGION_KEYS, REGION_KEYS], role)
            self.assertEqual([(r["plot_number"], r["revision"]) for r in response.data["regions"]], [("A1", 1), ("A2", 1)])

    def test_viewers_cannot_see_the_outlines_of_a_draft_or_a_replaced_plan(self):
        self.outline(self.p1, plan=self.draft)
        for role in sorted(ALL_ROLES - MANAGERS):
            self.login(role)
            self.assertEqual(self.client.get(self.list_url(self.draft)).status_code, 404, role)
        sps.activate_site_plan(self.draft, self.md, expected_active_id=self.active.pk)        # the first plan is replaced
        for role in sorted(ALL_ROLES - MANAGERS):
            self.login(role)
            self.assertEqual(self.client.get(self.list_url(self.active)).status_code, 404, role)
            self.assertEqual(self.client.get(self.list_url(self.draft)).status_code, 200, role)

    def test_managers_see_draft_and_replaced_outlines_and_are_told_which_can_be_edited(self):
        self.login("md")
        self.assertTrue(self.client.get(self.list_url(self.active)).data["editable"])
        self.assertTrue(self.client.get(self.list_url(self.draft)).data["editable"])
        sps.activate_site_plan(self.draft, self.md, expected_active_id=self.active.pk)
        replaced = self.client.get(self.list_url(self.active))
        self.assertEqual((replaced.status_code, replaced.data["editable"], len(replaced.data["regions"])), (200, False, 2))

    def test_nothing_about_a_plots_sale_or_buyer_is_in_the_response(self):
        self.sell(self.p1, price=987654, paid=123456)
        for role in sorted(ALL_ROLES):
            self.login(role)
            text = self.client.get(self.list_url()).content.decode()
            for needle in ("987654", "123456", "Ada Obi", "0801", "ada@x.test", "buyer", "price", "amount_paid", "status"):
                self.assertNotIn(needle, text, f"{role}: {needle}")

    def test_a_renamed_plot_shows_its_new_number(self):
        inv.rename_plot(self.p1, self.md, plot_number="A1-NEW", reason="Surveyor's numbering")
        self.login("viewer")
        self.assertEqual(self.client.get(self.list_url()).data["regions"][0]["plot_number"], "A1-NEW")

    def test_the_number_of_queries_does_not_grow_with_the_number_of_outlines(self):
        self.login("viewer")
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.list_url())
        for number in ("B1", "B2", "B3", "B4", "B5"):
            self.outline(self.plot(number), points=square(0.6, 0.1, 0.05))
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.list_url())
        self.assertEqual(len(many.captured_queries), len(few.captured_queries))

    def test_unknown_and_other_companys_plans_are_404(self):
        self.login("md")
        self.assertEqual(self.client.get(reverse("site-plan-regions", args=[999999])).status_code, 404)
        self.client.force_authenticate(self.user_b)
        self.assertEqual(self.client.get(self.list_url()).status_code, 404)


class RoleTests(RegionApiBase):
    def setUp(self):
        super().setUp()
        self.region = self.outline(self.p1)

    def writes(self):
        return [
            ("create", lambda: self.post_create(self.p2, square(0.5, 0.5))),
            ("edit", lambda: self.patch(self.region, square(0.3, 0.3), 1)),
            ("remove", lambda: self.remove(self.region, 1)),
            ("reassign", lambda: self.reassign(self.region, self.p2, 1)),
        ]

    def test_roles_that_may_not_manage_are_refused_and_nothing_changes(self):
        for role in sorted(ALL_ROLES - MANAGERS):
            self.login(role)
            for name, call in self.writes():
                before = self.state()
                self.assertEqual(call().status_code, 403, f"{role} {name}")
                self.assertEqual(self.state(), before, f"{role} {name}")

    def test_both_managing_roles_can_do_each_write(self):
        for role in sorted(MANAGERS):
            self.login(role)
            created = self.post_create(self.p2, square(0.5, 0.5))
            self.assertEqual(created.status_code, 201, role)
            region = SitePlanRegion.objects.get(pk=created.data["id"])
            self.assertEqual(self.patch(region, square(0.55, 0.5), 1).status_code, 200, role)
            self.assertEqual(self.reassign(region, self.p3, 2).status_code, 200, role)
            moved = SitePlanRegion.objects.get(plot=self.p3)
            self.assertEqual(self.remove(moved, 1).status_code, 200, role)
            self.assertEqual(SitePlanEvent.objects.filter(action="region_created").latest("id").actor, self.users[role])

    def test_anonymous_and_companyless_callers_are_refused(self):
        self.client.force_authenticate(None)
        before = self.state()
        for _, call in self.writes():
            self.assertIn(call().status_code, (401, 403))
        self.assertIn(self.client.get(self.list_url()).status_code, (401, 403))
        self.client.force_authenticate(self.no_company)
        for _, call in self.writes():
            self.assertEqual(call().status_code, 403)
        self.assertEqual(self.client.get(self.list_url()).status_code, 403)
        self.assertEqual(self.state(), before)

    def test_methods_that_are_not_offered(self):
        self.login("md")
        for method in ("put", "delete"):
            self.assertEqual(getattr(self.client, method)(self.one_url(self.region), {}, format="json").status_code, 405, method)
        self.assertEqual(self.client.delete(self.list_url()).status_code, 405)
        self.assertEqual(self.client.get(self.one_url(self.region)).status_code, 405)


class CompanyIsolationTests(RegionApiBase):
    def setUp(self):
        super().setUp()
        self.region = self.outline(self.p1)
        self.plan_b = self.make(1, estate=self.estate_b, actor=self.user_b, company=self.b)
        self.plot_b = inv.register_plot(self.b, self.user_b, estate=self.estate_b, plot_number="X1")
        self.client.force_authenticate(self.user_b)

    def test_another_companys_plan_and_outlines_do_not_exist_for_this_user(self):
        before = self.state()
        self.assertEqual(self.post_create(self.p2).status_code, 404)
        self.assertEqual(self.patch(self.region, square(0.3, 0.3), 1).status_code, 404)
        self.assertEqual(self.remove(self.region, 1).status_code, 404)
        self.assertEqual(self.reassign(self.region, self.plot_b, 1).status_code, 404)
        self.assertEqual(self.state(), before)

    def test_another_companys_plot_is_not_a_valid_choice(self):
        response = self.post_create(plot=self.p1, plan=self.plan_b)
        self.assertEqual(response.status_code, 400)
        self.assertIn("plot", response.data)
        self.assertEqual(SitePlanRegion.objects.filter(site_plan=self.plan_b).count(), 0)

    def test_an_outline_is_only_reachable_through_its_own_plan(self):
        mine = self.outline(self.plot_b, plan=self.plan_b, actor=self.user_b)
        self.assertEqual(self.patch(mine, square(0.3, 0.3), 1, plan=self.plan_b).status_code, 200)
        self.client.force_authenticate(self.md)
        other_plan_url = reverse("site-plan-edit-region", args=[self.draft.pk, self.region.pk])     # right company, wrong plan
        self.assertEqual(self.client.patch(other_plan_url, {"points": square(0.3, 0.3), "expected_revision": 1}, format="json").status_code, 404)


class CreateTests(RegionApiBase):
    def setUp(self):
        super().setUp()
        self.login("md")

    def test_a_plot_is_mapped(self):
        response = self.post_create(self.p1, square())
        self.assertEqual(response.status_code, 201, response.content)
        self.assertEqual(set(response.data), REGION_KEYS)
        self.assertEqual((response.data["plot"], response.data["plot_number"], response.data["revision"], response.data["points"]),
                         (self.p1.pk, "A1", 1, square()))
        event = SitePlanEvent.objects.get(action="region_created")
        self.assertEqual((event.actor, event.plot_label), (self.md, "A1"))

    def test_the_outline_is_stored_in_its_cleaned_form(self):
        response = self.post_create(self.p1, [[0.1234564, 0.1], [0.5, 0.1], [0.5, 0.5]])
        self.assertEqual(response.data["points"][0], [0.123456, 0.1])

    def test_a_bad_outline_is_a_400_with_the_reason(self):
        for points, fragment in (([[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]], "crosses or touches itself"),
                                 ([[0.1, 0.1], [0.5, 0.1]], "at least 3"),
                                 ([[0.1, 0.1], [2, 0.1], [0.5, 0.5]], "outside the plan"),
                                 ("not a list", "list of points"),
                                 ([[0.1, 0.1], [0.5, 0.1], [0.5, 0.5], [0.1, 0.1]], "repeats the first")):
            with self.subTest(points=points):
                response = self.post_create(self.p1, points)
                self.assertEqual(response.status_code, 400)
                self.assertIn(fragment, response.data["detail"])
        self.assertEqual(SitePlanRegion.objects.count(), 0)

    def test_missing_input(self):
        self.assertIn("plot", self.client.post(self.list_url(), {"points": square()}, format="json").data)
        self.assertIn("points", self.client.post(self.list_url(), {"plot": self.p1.pk}, format="json").data)
        self.assertIn("plot", self.client.post(self.list_url(), {"plot": 999999, "points": square()}, format="json").data)

    def test_a_plot_of_another_estate_is_a_400(self):
        stray = self.plot("B1", estate=inv.create_estate(self.a, self.md, name="Second Estate"))
        response = self.post_create(stray)
        self.assertEqual(response.status_code, 400)
        self.assertIn("not in the estate of this site plan", response.data["detail"])

    def test_mapping_a_plot_twice_is_a_409_that_names_the_existing_outline(self):
        first = self.outline(self.p1)
        response = self.post_create(self.p1, square(0.5, 0.5))
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["existing_region"], {"id": first.pk, "revision": 1})
        self.assertIn("'A1' is already mapped", response.data["detail"])

    def test_a_replaced_plan_is_a_409(self):
        sps.activate_site_plan(self.draft, self.md, expected_active_id=self.active.pk)
        before = self.state()
        response = self.post_create(plan=self.active)
        self.assertEqual(response.status_code, 409)
        self.assertIn("replaced by a newer site plan", response.data["detail"])
        self.assertEqual(self.state(), before)

    def test_a_draft_can_be_mapped(self):
        self.assertEqual(self.post_create(plan=self.draft).status_code, 201)


class EditTests(RegionApiBase):
    def setUp(self):
        super().setUp()
        self.region = self.outline(self.p1)
        self.login("manager")

    def test_an_outline_is_changed_and_its_revision_counts_up(self):
        response = self.patch(self.region, square(0.3, 0.3), 1)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.data["revision"], response.data["points"], set(response.data)), (2, square(0.3, 0.3), REGION_KEYS))
        self.assertEqual(self.patch(self.region, square(0.4, 0.4), 2).data["revision"], 3)

    def test_a_stale_edit_is_a_409_that_returns_the_current_outline(self):
        self.patch(self.region, square(0.3, 0.3), 1)
        response = self.patch(self.region, square(0.5, 0.5), 1)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(set(response.data), {"detail", "region"})
        self.assertEqual((response.data["region"]["revision"], response.data["region"]["points"], response.data["region"]["plot_number"]),
                         (2, square(0.3, 0.3), "A1"))
        self.assertIn("changed by someone else", response.data["detail"])
        self.assertEqual(SitePlanRegion.objects.get().points, square(0.3, 0.3))

    def test_nothing_to_change_and_bad_outlines_are_400(self):
        self.assertEqual(self.patch(self.region, square(), 1).data["detail"], "Nothing to change.")
        self.assertEqual(self.patch(self.region, [[0.1, 0.1], [0.5, 0.4], [0.5, 0.1], [0.1, 0.4]], 1).status_code, 400)
        self.assertEqual(SitePlanRegion.objects.get().revision, 1)

    def test_the_revision_must_be_sent_and_be_a_whole_number_of_one_or_more(self):
        url = self.one_url(self.region)
        self.assertIn("expected_revision", self.client.patch(url, {"points": square(0.3, 0.3)}, format="json").data)
        for bad in (0, -1, "x", True, 1.5, None):
            with self.subTest(bad=bad):
                self.assertEqual(self.client.patch(url, {"points": square(0.3, 0.3), "expected_revision": bad}, format="json").status_code, 400)
        self.assertIn("points", self.client.patch(url, {"expected_revision": 1}, format="json").data)

    def test_a_replaced_plan_is_a_409_until_it_is_active_again(self):
        sps.activate_site_plan(self.draft, self.md, expected_active_id=self.active.pk)
        self.assertEqual(self.patch(self.region, square(0.3, 0.3), 1).status_code, 409)
        sps.activate_site_plan(self.active, self.md, expected_active_id=self.draft.pk)
        self.assertEqual(self.patch(self.region, square(0.3, 0.3), 1).status_code, 200)

    def test_an_outline_that_is_gone_is_a_404(self):
        self.remove(self.region, 1)
        self.assertEqual(self.patch(self.region, square(0.3, 0.3), 1).status_code, 404)
        self.assertEqual(self.client.patch(reverse("site-plan-edit-region", args=[self.active.pk, 999999]),
                                           {"points": square(), "expected_revision": 1}, format="json").status_code, 404)


class RemoveAndReassignTests(RegionApiBase):
    def setUp(self):
        super().setUp()
        self.region = self.outline(self.p1)
        self.login("md")

    def test_a_plot_is_taken_off_the_plan(self):
        response = self.remove(self.region, 1)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, {"removed": {"id": self.region.pk, "plot": self.p1.pk, "plot_number": "A1", "revision": 1}})
        self.assertFalse(SitePlanRegion.objects.exists())
        self.assertEqual(self.remove(self.region, 1).status_code, 404)

    def test_a_stale_removal_is_a_409_with_the_current_outline(self):
        self.patch(self.region, square(0.3, 0.3), 1)
        response = self.remove(self.region, 1)
        self.assertEqual((response.status_code, response.data["region"]["revision"]), (409, 2))
        self.assertEqual(SitePlanRegion.objects.count(), 1)

    def test_removing_needs_the_revision(self):
        self.assertEqual(self.client.post(self.one_url(self.region, name="site-plan-remove-region"), {}, format="json").status_code, 400)

    def test_an_outline_is_moved_to_another_plot_in_one_step(self):
        response = self.reassign(self.region, self.p2, 1)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual((response.data["plot"], response.data["plot_number"], response.data["revision"], response.data["points"]),
                         (self.p2.pk, "A2", 1, square()))
        self.assertNotEqual(response.data["id"], self.region.pk)
        self.assertEqual(list(SitePlanRegion.objects.values_list("plot_id", flat=True)), [self.p2.pk])

    def test_moving_onto_a_mapped_plot_is_a_409_and_changes_nothing(self):
        other = self.outline(self.p2, points=square(0.5, 0.5))
        before = self.state()
        response = self.reassign(self.region, self.p2, 1)
        self.assertEqual((response.status_code, response.data["existing_region"]), (409, {"id": other.pk, "revision": 1}))
        self.assertEqual(self.state(), before)

    def test_moving_to_the_same_plot_a_stale_revision_and_a_foreign_plot(self):
        self.assertEqual(self.reassign(self.region, self.p1, 1).status_code, 400)
        self.assertEqual(self.reassign(self.region, self.p2, 7).status_code, 409)
        foreign = inv.register_plot(self.b, self.user_b, estate=self.estate_b, plot_number="X1")
        response = self.reassign(self.region, foreign, 1)
        self.assertEqual(response.status_code, 400)
        self.assertIn("plot", response.data)


class MappedCountTests(RegionApiBase):
    def counts(self, role="viewer"):
        self.login(role)
        return {row["version"]: row["mapped_count"] for row in self.client.get(self.list_url_estate()).data["plans"]}

    def list_url_estate(self):
        return reverse("site-plan-list") + f"?estate={self.estate.pk}"

    def test_the_plan_list_says_how_many_plots_are_mapped_on_each_version(self):
        self.assertEqual(self.counts("md"), {2: 0, 1: 0})
        r1 = self.outline(self.p1)
        self.outline(self.p2, points=square(0.5, 0.5))
        self.outline(self.p1, plan=self.draft)
        self.assertEqual(self.counts("md"), {2: 1, 1: 2})
        self.assertEqual(self.counts("viewer"), {1: 2})                 # a viewer sees the active plan only
        rs.remove_region(r1, self.md, expected_revision=1)
        self.assertEqual(self.counts("md"), {2: 1, 1: 1})

    def test_it_is_in_the_detail_and_in_the_upload_and_activation_answers(self):
        self.outline(self.p1)
        self.login("md")
        self.assertEqual(self.client.get(reverse("site-plan-detail", args=[self.active.pk])).data["mapped_count"], 1)
        activated = self.activate(self.draft, self.active.pk)
        self.assertEqual(activated.data["plan"]["mapped_count"], 0)
        uploaded = self.post_upload(make_png(tag=5))
        self.assertEqual(uploaded.data["plan"]["mapped_count"], 0)

    def test_one_query_counts_for_every_plan_not_one_per_plan(self):
        self.login("md")
        with CaptureQueriesContext(connection) as few:
            self.client.get(self.list_url_estate())
        for tag in (6, 7, 8):
            self.make(tag)
        with CaptureQueriesContext(connection) as many:
            self.client.get(self.list_url_estate())
        self.assertEqual(len(many.captured_queries), len(few.captured_queries))


class SessionPathTests(RegionApiBase):
    """A browser: a real session with CSRF enforced."""
    TOKEN = "a" * 32

    def test_a_manager_can_map_and_edit_with_a_session_and_a_csrf_token(self):
        browser = APIClient(enforce_csrf_checks=True)
        self.assertTrue(browser.login(username="md_a", password="x"))
        browser.cookies["csrftoken"] = self.TOKEN
        created = browser.post(self.list_url(), {"plot": self.p1.pk, "points": square()}, format="json", HTTP_X_CSRFTOKEN=self.TOKEN)
        self.assertEqual(created.status_code, 201, created.content)
        edited = browser.patch(reverse("site-plan-edit-region", args=[self.active.pk, created.data["id"]]),
                               {"points": square(0.3, 0.3), "expected_revision": 1}, format="json", HTTP_X_CSRFTOKEN=self.TOKEN)
        self.assertEqual((edited.status_code, edited.data["revision"]), (200, 2))
        refused = browser.post(self.list_url(), {"plot": self.p2.pk, "points": square(0.5, 0.5)}, format="json")
        self.assertEqual(refused.status_code, 403)                       # no CSRF token
        self.assertEqual(SitePlanRegion.objects.count(), 1)
