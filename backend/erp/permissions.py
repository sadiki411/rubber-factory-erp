from django.http import JsonResponse
from django.views.static import serve
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission, SAFE_METHODS


READ_ONLY_GROUP_NAME = "GPT只读测试"
BUSINESS_MANAGER_GROUP_NAME = "ERP经营与绩效管理"
TABLET_GROUP_NAME = "品检派工平板"
DISPATCH_READONLY_GROUP_NAME = "品检派工与现场只读"
READ_ONLY_WRITE_MESSAGE = "此账号为只读测试账号，只能查看数据，不能新增、修改或删除。"


def is_read_only_user(user) -> bool:
    """All ordinary business writes must stay closed for dispatch readers."""

    return bool(
        user
        and user.is_authenticated
        and (user.groups.filter(name=READ_ONLY_GROUP_NAME).exists() or is_dispatch_readonly(user))
    )


def is_dispatch_tablet(user):
    return bool(user and user.is_authenticated and user.groups.filter(name=TABLET_GROUP_NAME).exists())


def is_dispatch_reader_member(user):
    return bool(user and user.is_authenticated and user.groups.filter(name=DISPATCH_READONLY_GROUP_NAME).exists())


def is_dispatch_readonly(user):
    """The restricted tablet and the legacy read-only role both take precedence."""
    return (is_dispatch_reader_member(user)
            and not user.groups.filter(name__in=[TABLET_GROUP_NAME, READ_ONLY_GROUP_NAME]).exists())


class TabletBoundary:
    """Default deny outside dispatch, including non-DRF views and admin.

    A session issued to a tablet never becomes an unrestricted session if
    the group is removed. Use the resolved route, not a URL prefix.
    """
    allowed = {"auth-login", "auth-logout", "auth-session", "health", "dispatch-board"}

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        route = request.resolver_match.view_name
        if view_func is serve or route in {"auth-login", "auth-logout", "health"}:
            return
        if not request.user.is_authenticated:
            return
        tablet = is_dispatch_tablet(request.user)
        reader = is_dispatch_reader_member(request.user)
        if ((request.session.get("dispatch_only") and not tablet)
                or (request.session.get("dispatch_readonly") and not reader)):
            from django.contrib.auth import logout
            logout(request)
            if route != "auth-session":
                return JsonResponse({"detail": "平板权限已变更，请重新登录。"}, status=403)
        if tablet and route not in self.allowed:
            return JsonResponse({"detail": "此账号仅可使用品检派工。",
                                 "code": "business_management_required"}, status=403)
        # Even non-DRF views cannot bypass this boundary. Only the resolved
        # board route may receive a business write, subject to BoardAccess.
        if reader and (request.resolver_match.app_name == "admin" or route in {"schema", "swagger-ui"}
                       or (request.method not in SAFE_METHODS and route != "dispatch-board")):
            return JsonResponse({"detail": "此账号仅可操作后道派工，其他现场业务只读。"}, status=403)


def can_manage_business(user) -> bool:
    return bool(
        user
        and user.is_authenticated
        and user.is_active
        and not is_dispatch_tablet(user)
        and not is_read_only_user(user)
        and (user.is_superuser or user.groups.filter(name=BUSINESS_MANAGER_GROUP_NAME).exists())
    )


class BusinessManagementRequired(PermissionDenied):
    def __init__(self, detail="需要经营与绩效管理权限。"):
        super().__init__({
            "detail": detail,
            "code": "business_management_required",
        })


class CanManageBusiness(BasePermission):
    def has_permission(self, request, view):
        if not request.user.is_authenticated:
            return False
        if request.method not in SAFE_METHODS and is_read_only_user(request.user):
            raise BusinessManagementRequired(READ_ONLY_WRITE_MESSAGE)
        if not can_manage_business(request.user):
            raise BusinessManagementRequired()
        return True


class IsAuthenticatedWithReadOnlyGuard(BasePermission):
    """Allow normal authenticated users to write, but keep test accounts read-only."""

    message = READ_ONLY_WRITE_MESSAGE

    def has_permission(self, request, view):
        user = request.user
        if not user or not user.is_authenticated or is_dispatch_tablet(user):
            return False
        if request.method in SAFE_METHODS:
            return True
        return not is_read_only_user(user)
