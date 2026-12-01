"""Where the bytes of a site plan image are kept.

Version 1 keeps them in the database (SitePlanImage), because the hosting filesystem is not persistent. Callers use
the store and never touch SitePlanImage directly, so moving the bytes to object storage later means writing one more
class here and changing the `storage_backend` a new plan is given, not changing the site-plan domain. Which store
holds a plan's bytes is recorded on the plan (SitePlan.storage_backend), so old and new plans can coexist.
"""
from .models import SitePlanImage


class ImageStore:
    backend = ""

    def save(self, plan, data):
        """Store `data` (bytes) for `plan`. Called inside the transaction that creates the plan."""
        raise NotImplementedError

    def read(self, plan):
        """The bytes stored for `plan`."""
        raise NotImplementedError


class DatabaseImageStore(ImageStore):
    backend = "database"

    def save(self, plan, data):
        SitePlanImage.objects.create(site_plan=plan, data=data)

    def read(self, plan):
        # only("data"): nothing else is needed, and the plan's own metadata is on SitePlan.
        return bytes(SitePlanImage.objects.only("data").get(pk=plan.pk).data)


_STORES = {DatabaseImageStore.backend: DatabaseImageStore()}

DEFAULT_BACKEND = DatabaseImageStore.backend


def store_for(backend):
    try:
        return _STORES[backend]
    except KeyError:
        raise ValueError(f"Unknown site plan image storage backend {backend!r}.") from None
