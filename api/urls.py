from django.urls import include, path
from rest_framework.routers import SimpleRouter

from api.views.auth import CsrfView, LoginView, LogoutView, MeView
from api.views.dashboard import DashboardViewSet, MyQueueView
from api.views.documents import DocumentTypeViewSet
from api.views.sale_documents import SaleDocumentViewSet
from api.views.imports import ImportBatchViewSet
from api.views.inventory import InventoryEstateViewSet, InventoryPlotViewSet
from api.views.units import InventoryUnitViewSet, UnitBoardView, UnitViewSet
from api.views.plot_board import PlotBoardView
from api.views.exports import ExportsViewSet
from api.views.reports import ReportsViewSet
from api.views.obligations import ObligationTypeViewSet, ObligationViewSet
from api.views.reference import (
    BuyerViewSet, DepartmentViewSet, EstateViewSet, PlotViewSet, SaleViewSet, UserViewSet,
)
from api.views.passwords import ChangePasswordView, ResetPasswordView, SetPasswordView
from api.views.sales_desk import SalesDeskViewSet
from api.views.site_plan import SitePlanViewSet
from api.views.staff import StaffViewSet

router = SimpleRouter()
router.register("estates", EstateViewSet, basename="estate")
router.register("plots", PlotViewSet, basename="plot")
router.register("buyers", BuyerViewSet, basename="buyer")
router.register("sales", SaleViewSet, basename="sale")
router.register("sales-desk", SalesDeskViewSet, basename="sales-desk")
router.register("departments", DepartmentViewSet, basename="department")
router.register("users", UserViewSet, basename="user")
router.register("staff", StaffViewSet, basename="staff")
router.register("obligation-types", ObligationTypeViewSet, basename="obligation-type")
router.register("document-types", DocumentTypeViewSet, basename="document-type")
router.register("sale-documents", SaleDocumentViewSet, basename="sale-document")
router.register("obligations", ObligationViewSet, basename="obligation")
router.register("imports", ImportBatchViewSet, basename="import")
router.register("dashboard", DashboardViewSet, basename="dashboard")
# Reports by kind of sale (plot / unit / package). Additive: the dashboard payloads above are unchanged.
router.register("reports", ReportsViewSet, basename="reports")
# CSV exports (the first use of the `export` action; every one also needs the read permission of its data).
router.register("exports", ExportsViewSet, basename="exports")
# Estate and plot inventory writes (MD and Manager). /api/estates/ and /api/plots/ above stay read-only.
router.register("inventory/estates", InventoryEstateViewSet, basename="inventory-estate")
router.register("inventory/plots", InventoryPlotViewSet, basename="inventory-plot")
router.register("inventory/units", InventoryUnitViewSet, basename="inventory-unit")
router.register("units", UnitViewSet, basename="unit")
# Estate site plans: versions of an estate's layout image (reads: every role; writes: MD and Manager).
router.register("site-plans", SitePlanViewSet, basename="site-plan")

urlpatterns = [
    path("auth/csrf/", CsrfView.as_view(), name="auth-csrf"),
    path("auth/login/", LoginView.as_view(), name="auth-login"),
    path("auth/logout/", LogoutView.as_view(), name="auth-logout"),
    path("auth/me/", MeView.as_view(), name="auth-me"),
    path("auth/set-password/", SetPasswordView.as_view(), name="auth-set-password"),
    path("auth/reset-password/", ResetPasswordView.as_view(), name="auth-reset-password"),
    path("auth/change-password/", ChangePasswordView.as_view(), name="auth-change-password"),
    path("me/queue/", MyQueueView.as_view(), name="my-queue"),
    path("plot-board/", PlotBoardView.as_view(), name="plot-board"),
    path("unit-board/", UnitBoardView.as_view(), name="unit-board"),
    path("", include(router.urls)),
]
