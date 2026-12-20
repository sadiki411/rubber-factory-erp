from django.db import OperationalError
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import BasePermission, SAFE_METHODS
from rest_framework.response import Response
from rest_framework.views import APIView

from erp.permissions import (
    CanManageBusiness, READ_ONLY_WRITE_MESSAGE, can_manage_business, is_dispatch_readonly, is_dispatch_tablet,
    is_read_only_user,
)
from .audit import audit_rows
from .board import board, log_query
from .models import DispatchEvent, Stage, WorkLog
from .reports import build_report
from .services import dispatch


class BoardAccess(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if is_dispatch_readonly(user):
            return user.is_active
        if request.method not in SAFE_METHODS and is_read_only_user(user):
            raise PermissionDenied(READ_ONLY_WRITE_MESSAGE)
        return bool(user.is_authenticated and user.is_active
                    and (is_dispatch_tablet(user) or can_manage_business(user)))


class DispatchCommandSerializer(serializers.Serializer):
    request_id = serializers.UUIDField()
    version = serializers.IntegerField(min_value=0)
    action = serializers.ChoiceField(choices=[
        "start", "route", "pause", "finish", "resume", "reopen", "edit", "void", "restore",
    ])
    log_id = serializers.IntegerField(min_value=1, required=False)
    source_key = serializers.CharField(max_length=100, required=False)
    stage = serializers.ChoiceField(choices=[*Stage.values, "RESET"], required=False)
    process = serializers.ChoiceField(choices=WorkLog.Process.values, required=False)
    employee_id = serializers.IntegerField(min_value=1, required=False, allow_null=True, default=None)
    employee_ids = serializers.ListField(child=serializers.IntegerField(min_value=1),
                                         required=False, allow_empty=False)
    pack_count = serializers.IntegerField(min_value=1, max_value=2147483647, required=False, allow_null=True)
    expected_pieces_per_pack = serializers.IntegerField(min_value=1, max_value=2147483647, required=False)
    output_pieces = serializers.IntegerField(min_value=1, max_value=2147483647, required=False, allow_null=True)
    temporary = serializers.BooleanField(default=False)
    started_at = serializers.DateTimeField(required=False)
    ended_at = serializers.DateTimeField(required=False, allow_null=True)
    notes = serializers.CharField(max_length=500, default="", allow_blank=True)
    overtime = serializers.BooleanField(default=False)

    def validate(self, attrs):
        fields = {
            "route": ("source_key", "stage"),
            "start": ("source_key", "process"),
            "edit": ("log_id", "source_key", "process", "started_at", "ended_at"),
        }.get(attrs["action"], ("log_id",))
        if any(field not in attrs for field in fields):
            raise serializers.ValidationError({"detail": "派工信息不完整，请核对。"})
        if "employee_ids" in attrs:
            people = attrs["employee_ids"]
            if attrs["action"] != "start" or attrs.get("employee_id") or attrs["process"] == "MACHINE":
                raise serializers.ValidationError({"detail": "多人安排只用于人工开工，请核对人员。"})
            if len(people) != len(set(people)):
                raise serializers.ValidationError({"detail": "同一人只能选择一次。"})
        if {"pack_count", "output_pieces"} & attrs.keys():
            if attrs["action"] not in ("finish", "edit"):
                raise serializers.ValidationError({"detail": "请在完工或更正时填报产出。"})
            if attrs.get("pack_count") and attrs.get("output_pieces"):
                raise serializers.ValidationError({"detail": "包数和件数只需填写一项。"})
        return attrs


@method_decorator(never_cache, name="dispatch")
class BoardView(APIView):
    permission_classes = [BoardAccess]

    @extend_schema(responses=dict)
    def get(self, request):
        return Response(board(can_manage_business(request.user)))

    @extend_schema(request=DispatchCommandSerializer, responses=dict)
    def post(self, request):
        command = DispatchCommandSerializer(data=request.data)
        command.is_valid(raise_exception=True)
        try:
            return Response(dispatch(request.user, can_manage_business(request.user), command.validated_data))
        except OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            return Response({"detail": "系统忙，请按原操作重试。"}, status=503)


@method_decorator(never_cache, name="dispatch")
class ReportView(APIView):
    permission_classes = [CanManageBusiness]

    @extend_schema(responses=dict)
    def get(self, request):
        return Response(build_report(list(log_query().exclude(status="VOID"))))


@method_decorator(never_cache, name="dispatch")
class AuditView(APIView):
    permission_classes = [CanManageBusiness]

    @extend_schema(responses=dict)
    def get(self, request):
        events = DispatchEvent.objects.select_related("actor").defer("actor__password").order_by("-pk")
        return Response({"events": audit_rows(events)})
