from rest_framework.permissions import SAFE_METHODS, BasePermission

from tracker.models import User

MD = User.Role.MD.value
MANAGER = User.Role.MANAGER.value
STAFF = User.Role.STAFF.value
SALES = User.Role.SALES.value
VIEWER = User.Role.VIEWER.value
ALL_ROLES = {MD, MANAGER, STAFF, SALES, VIEWER}

# Single source of truth for "who may do what" (mirrors Part E of the component guide).
# Object-level rules (e.g. staff may edit only their own / their department's obligations)
# are added in Week 2 on top of this role check.
MATRIX = {
    "view_reference": ALL_ROLES,
    "view_home": ALL_ROLES,
    "view_my_queue": {MD, MANAGER, STAFF},
    "view_dashboard": {MD, MANAGER, VIEWER},
    "view_obligations": ALL_ROLES,
    "view_history": {MD, MANAGER, STAFF, VIEWER},
    "edit_obligation": {MD, MANAGER, STAFF},
    "bulk_update": {MD, MANAGER},
    "import_data": {MD, MANAGER},
    "manage_settings": {MD, MANAGER},
    "manage_document_catalogue": {MD, MANAGER},
    # Sale documents: separate actions on purpose, so issuance can be widened later by editing one line.
    "manage_sale_documents": {MD, MANAGER},
    "issue_document": {MD, MANAGER},
    "manage_sales": {MD, MANAGER},
    # Estate and plot inventory: separate actions on purpose, so either can be widened or narrowed by editing one
    # line. The board shows every role plot numbers and available/sold; what more a role sees (payment state, the
    # sale to open) is decided by view_sales, not here.
    "view_plot_board": ALL_ROLES,
    "manage_inventory": {MD, MANAGER},
    # Estate site plans (the uploaded layout image of an estate and, later, the plots mapped on it): again separate
    # actions on purpose. Everyone who can read the plot board sees the active plan; only MD and Manager upload
    # versions, activate one, or (later) map plots. Neither is implied by manage_inventory.
    "view_site_plan": ALL_ROLES,
    "manage_site_plan": {MD, MANAGER},
    # Staff accounts: which roles each may manage is decided in tracker/staff_services.py (ROLE_MANAGES).
    "manage_users": {MD, MANAGER},
    # Sales desk: separate actions on purpose, so a Finance role can be added later by editing one line each.
    # The Sales role runs the day-to-day sales process with the four actions below. It deliberately does NOT hold
    # reverse_payment, manage_sales (cancel / reinstate), manage_sale_documents, issue_document, manage_inventory,
    # view_dashboard or export: those stay with MD and Manager (see the Sales role permissions notes).
    "view_sales": {MD, MANAGER, SALES},
    "add_sale": {MD, MANAGER, SALES},
    "record_payment": {MD, MANAGER, SALES},
    "reverse_payment": {MD, MANAGER},
    "edit_buyer": {MD, MANAGER, SALES},
    # Company-wide money drawn from every sale (contract value, collected, balance due, payments on cancelled
    # sales). view_sales lets a role work with individual sales and see counts; this is the separate, narrower key
    # for the company-wide totals, so widening view_sales can never widen the totals. Checked by the API, not the screen.
    "view_sales_financials": {MD, MANAGER},
    "upload_attachment": {MD, MANAGER, STAFF},
    "download_attachment": {MD, MANAGER, STAFF, VIEWER},
    "buyer_message": {MD, MANAGER, STAFF, SALES},
    "export": {MD, MANAGER, VIEWER},
}


def can(user, action):
    """True only for an authenticated user who belongs to a company and whose role allows the action."""
    if not (user and user.is_authenticated and user.company_id):
        return False
    return user.role in MATRIX[action]


class IsCompanyUser(BasePermission):
    """Any authenticated user attached to a company."""

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.company_id)


class ActionPermission(BasePermission):
    """Views declare what they need. A view that declares nothing, or leaves an action unmapped, is DENIED.

    - `required_action = "name"`            one action for the whole view, or
    - `required_actions = {"list": "name"}` a map from the ViewSet action to the action it needs.
    """

    def has_permission(self, request, view):
        mapping = getattr(view, "required_actions", None)
        if mapping is not None:
            view_action = getattr(view, "action", None)
            if view_action is None:
                # The HTTP method has no handler on this viewset (e.g. DELETE on a list that is not
                # deletable). Let a logged-in company user receive the honest 405; nothing runs.
                user = request.user
                return bool(user and user.is_authenticated and user.company_id)
            action = mapping.get(view_action)
        else:
            action = getattr(view, "required_action", None)
        if action is None:
            return False
        return can(request.user, action)


def _may_edit(user, obligation):
    """Role and ownership rule. MD and Manager may edit any obligation; Staff only their own or their department's."""
    if user.role in (MD, MANAGER):
        return True
    if user.role == STAFF:
        return obligation.owner_id == user.id or (
            user.department_id is not None and obligation.department_id == user.department_id)
    return False


def can_edit_obligation(user, obligation):
    """What the screen uses to show or hide edit controls: allowed role, same company, ownership rule,
    and the sale must still be active."""
    return (
        can(user, "edit_obligation")
        and obligation.company_id == user.company_id
        and obligation.sale.status == "active"
        and _may_edit(user, obligation)
    )


class CanEditObligation(BasePermission):
    """Object-level rule on top of the role matrix (a cancelled sale is answered with 409 by the service)."""

    def has_object_permission(self, request, view, obj):
        if request.method in SAFE_METHODS:
            return True
        return _may_edit(request.user, obj)
