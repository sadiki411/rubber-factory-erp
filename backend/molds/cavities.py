"""Revision-checked cavity drawings, point history and mount acknowledgements."""
import math
import re

from django.core import signing
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError

from erp.permissions import is_read_only_user
from .models import CavityMap, CavityPoint, MoldAsset

Status = CavityPoint.Status
FACES = ("下模", "上模", "都有", "待查")
DEFECTS = ("毛边厚", "崩口", "缺胶", "拉伤", "脏污积垢", "尺寸偏", "包风排气", "其他")
POINT_FIELDS = ("code", "status", "face", "defect", "note", "method", "repairs", "spots")


def row_counts(layout):
    double = layout["kind"] in ("double", "double-offset")
    stagger = layout["kind"] in ("offset", "double-offset")
    for i in range(1, layout["rows"] * (2 if double else 1) + 1):
        default = layout["even_columns"] if stagger and i % 2 == 0 else layout["columns"]
        yield layout["overrides"].get(str(i), default)


def coordinates(layout):
    hidden = set(layout["hidden"])
    return [f"R{r}-C{c}" for r, count in enumerate(row_counts(layout), 1)
            for c in range(1, count + 1) if f"R{r}-C{c}" not in hidden]


class LayoutSerializer(serializers.Serializer):
    row_order = serializers.ChoiceField(choices=("bottom-up", "top-down"), default="bottom-up")
    kind = serializers.ChoiceField(choices=("grid", "offset", "double", "double-offset"))
    rows = serializers.IntegerField(min_value=1, max_value=100)
    columns = serializers.IntegerField(min_value=1, max_value=100)
    even_columns = serializers.IntegerField(min_value=1, max_value=100)
    overrides = serializers.DictField(child=serializers.IntegerField(min_value=1, max_value=100), default=dict)
    hidden = serializers.ListField(child=serializers.CharField(max_length=16), max_length=4096, default=list)
    shape = serializers.ChoiceField(choices=("circle", "ring", "square"))
    width = serializers.FloatField(min_value=0.1, max_value=10000, allow_null=True, default=None)
    height = serializers.FloatField(min_value=0.1, max_value=10000, allow_null=True, default=None)
    hinge = serializers.ChoiceField(choices=("", "左", "右", "前", "后"), default="后")
    stamp = serializers.ChoiceField(choices=("", "左前", "右前", "左后", "右后"), default="")

    def validate(self, attrs):
        if any(value is not None and not math.isfinite(value) for value in (attrs["width"], attrs["height"])):
            raise ValidationError("请输入有效的模具尺寸。")
        counts = list(row_counts(attrs))
        if set(attrs["overrides"]) - {str(i + 1) for i in range(len(counts))}:
            raise ValidationError("请核对单排调整的排号。")
        if sum(counts) > 4096:
            raise ValidationError("单张图最多支持 4096 个位置。")
        hidden = attrs["hidden"]
        valid = coordinates(attrs)
        if len(valid) + len(hidden) != sum(counts):
            raise ValidationError("空位重复或超出布局范围。")
        if not valid:
            raise ValidationError("请至少保留一个有效孔位。")
        return attrs


class SpotSerializer(serializers.Serializer):
    id = serializers.CharField(max_length=16)
    x = serializers.FloatField(min_value=-1.2, max_value=1.2)
    y = serializers.FloatField(min_value=-1.2, max_value=1.2)
    zone = serializers.ChoiceField(choices=("内圈", "中径", "外圈", "内侧", "中心", "外侧"), required=False)
    note = serializers.CharField(max_length=60, allow_blank=True, default="")

    def to_internal_value(self, data):
        if isinstance(data, dict) and not isinstance(data.get("id"), str):
            raise ValidationError("定点编号应为字符串。")
        return super().to_internal_value(data)

    def validate(self, attrs):
        radius = math.hypot(attrs["x"], attrs["y"])
        if not math.isfinite(radius):
            raise ValidationError("孔内位置坐标必须为有限数值。")
        attrs.setdefault("zone", "内圈" if radius < 0.66 else "中径" if radius <= 0.88 else "外圈")
        return attrs


class CavityCommand(serializers.Serializer):
    revision = serializers.IntegerField(min_value=0)
    action = serializers.ChoiceField(choices=("LAYOUT", "OPEN_REPAIR", "DEAD_CAVITY", "EDIT", "FINISH",
                                             "REOPEN", "DELETE", "RELEASE", "UNDO"))
    layout = LayoutSerializer(required=False)
    remap_rows = serializers.BooleanField(required=False)
    spots = SpotSerializer(many=True, max_length=20, required=False)
    sync_default = serializers.BooleanField(default=False)
    expected_default = serializers.IntegerField(required=False, allow_null=True)
    codes = serializers.ListField(child=serializers.CharField(max_length=16), max_length=4096, default=list)
    face = serializers.ChoiceField(choices=FACES, required=False)
    defect = serializers.ChoiceField(choices=DEFECTS, required=False)
    note = serializers.CharField(max_length=300, allow_blank=True, required=False)
    method = serializers.CharField(max_length=300, allow_blank=True, required=False)

    def validate_spots(self, value):
        if len({spot["id"] for spot in value}) != len(value):
            raise ValidationError("孔内定点编号不能重复。")
        return value

    def validate_layout(self, value):
        # Clients predating row_order must be able to edit an old diagram safely.
        if "row_order" not in self.initial_data["layout"]:
            value.pop("row_order", None)
        return value


def with_cavity_counts(queryset):
    return queryset.select_related("cavity_map").annotate(
        open_repairs=Count("cavity_map__points", filter=Q(cavity_map__points__status=Status.OPEN)),
        dead_cavities=Count("cavity_map__points", filter=Q(cavity_map__points__status=Status.DEAD)),
    )


def summary(mold):
    diagram = getattr(mold, "cavity_map", None)
    if not diagram:
        return {"mapped": False, "open": 0, "dead": 0, "total": None, "effective": None}
    total = sum(row_counts(diagram.layout)) - len(diagram.layout["hidden"])
    if hasattr(mold, "open_repairs"):
        opened, dead = mold.open_repairs, mold.dead_cavities
    else:
        states = list(diagram.points.values_list("status", flat=True))
        opened, dead = states.count(Status.OPEN), states.count(Status.DEAD)
    return {"mapped": True, "open": opened, "dead": dead, "total": total, "effective": total - dead}


def point_state(point):
    return {key: getattr(point, key) for key in POINT_FIELDS}


def report(diagram, mold, user, *, mounting=False):
    points = list(diagram.points.values(*POINT_FIELDS)) if diagram else []
    payload = {
        "mold_id": mold.pk, "asset_code": mold.asset_code, "default_cavities": mold.default_cavities,
        "layout": {"row_order": "top-down", **diagram.layout} if diagram else None,
        "revision": diagram.revision if diagram else 0,
        "points": points, "writable": not is_read_only_user(user) and mold.is_active,
        "admin": user.is_superuser and not is_read_only_user(user),
    }
    if mounting and diagram and any(p["status"] == Status.OPEN for p in points):
        payload["repair_confirmation"] = signing.dumps(
            [user.pk, mold.pk, diagram.revision], salt="molds.mount"
        )
    return payload


def mapped_code(code, rows):
    row, _, column = code[1:].partition("-C")
    return f"R{rows[row]}-C{column}"


def point_events(diagram, code, *, include_mounts=True):
    # Walk the immutable timeline backwards. A reversal is its own inverse.
    rows = diagram.events.select_related("actor").order_by("-id")
    for event in rows.iterator():
        if not code:
            yield event
        elif event.action == "LAYOUT":
            mapping = event.after.get("remapped_rows")
            if mapping and code[1:].partition("-C")[0] in mapping:
                code = mapped_code(code, mapping)
        elif event.action == "MOUNT":
            if include_mounts and any(p["code"] == code for p in event.after["points"]):
                yield event
        elif event.code == code:
            yield event


def events(diagram, code):
    if not diagram or (code and not re.fullmatch(r"R[1-9][0-9]*-C[1-9][0-9]*", code)):
        return []
    result = []
    for event in point_events(diagram, code):
        result.append({
            "id": event.pk, "code": event.code, "action": event.action,
            "actor": event.actor.get_full_name() or event.actor.get_username(),
            "created_at": event.created_at, "before": event.before, "after": event.after,
        })
    return result


def reverse_rows(diagram, layout):
    old_count = len(list(row_counts(diagram.layout)))
    count = len(list(row_counts(layout)))
    if count != old_count:
        raise ValidationError("保留物理位置时不能同时改变总排数，请分开调整。")
    mapping = {str(r): count + 1 - r for r in range(1, count + 1)}
    # The submitted exceptions are in the ORIGINAL numbering, just like the points.
    checked = LayoutSerializer(data={
        **layout,
        "hidden": [mapped_code(code, mapping) for code in layout["hidden"]],
        "overrides": {str(mapping[r]): n for r, n in layout["overrides"].items()},
    })
    checked.is_valid(raise_exception=True)
    result = checked.validated_data
    # Reversing an even number of staggered rows also reverses the half-pitch shift.
    if result["kind"].endswith("offset") and (diagram.layout.get("offset_first", False) != (count % 2 == 0)):
        result["offset_first"] = True
    valid = set(coordinates(result))
    points = list(diagram.points.select_for_update())
    targets = []
    for point in points:
        row = point.code[1:].partition("-C")[0]
        if row not in mapping or mapped_code(point.code, mapping) not in valid:
            raise ValidationError(f"{point.code} 换排后越界或落在空位，请核对奇偶排孔数。")
        targets.append(mapped_code(point.code, mapping))
    if list(row_counts(result))[::-1] != list(row_counts(diagram.layout)) or layout["kind"] != diagram.layout["kind"]:
        raise ValidationError("保留物理位置时各排孔数和排布必须相符，请先单独换排并核对奇偶排。")
    # Two phases also cover occupied symmetric pairs under the unique constraint.
    for index, point in enumerate(points):
        point.code = f"~{index}"
    CavityPoint.objects.bulk_update(points, ["code"])
    for point, code in zip(points, targets):
        point.code = code
    CavityPoint.objects.bulk_update(points, ["code"])
    return result, mapping


@transaction.atomic
def save_layout(diagram, mold, user, data, remap_rows=False):
    layout = data.get("layout")
    if not layout:
        raise ValidationError("缺少穴位布局。")
    original_order = diagram.layout.get("row_order", "top-down") if diagram else "bottom-up"
    layout = {"row_order": original_order, **layout}
    if diagram and diagram.layout.get("offset_first") and layout["kind"].endswith("offset"):
        layout["offset_first"] = True
    mapping = None
    if diagram and layout["row_order"] != original_order:
        if remap_rows:
            layout, mapping = reverse_rows(diagram, layout)
        elif "remap_rows" not in data and diagram.points.exists():
            raise ValidationError("变更行号方向时请明确是否保持原定点物理位置。")
    valid = set(coordinates(layout))
    if diagram:
        protected = diagram.points.filter(Q(status__in=[Status.OPEN, Status.DEAD]) | Q(repairs__gt=0))
        missing = set(protected.values_list("code", flat=True)) - valid
        if missing:
            raise ValidationError(f"不能隐藏有定点或修模履历的孔位：{'、'.join(sorted(missing)[:10])}")
    before = {"layout": diagram.layout if diagram else None, "default": mold.default_cavities}
    if data["sync_default"]:
        if "expected_default" not in data or mold.default_cavities != data["expected_default"]:
            raise ValidationError("台账默认孔数已变化，请刷新核对。")
        mold.default_cavities = len(valid)
        mold.save(update_fields=["default_cavities", "updated_at"])
    diagram = diagram or CavityMap(mold=mold)
    diagram.layout = layout
    diagram.revision += 1
    diagram.save()
    after = {"layout": layout, "default": mold.default_cavities}
    if mapping:
        after["remapped_rows"] = mapping
    diagram.events.create(action="LAYOUT", actor=user, before=before, after=after)
    return diagram


def change_point(diagram, point, data, user, number):
    before = point_state(point)
    status, action = point.status, data["action"]
    if status == Status.DEAD and action != "EDIT" and not user.is_superuser:
        raise PermissionDenied("仅管理员可以解除死定点。")
    if action == "OPEN_REPAIR" and status in (Status.CLEAR, Status.FIXED):
        if not data.get("face") or not data.get("defect"):
            raise ValidationError("请选择模面和缺陷。")
        point.status = Status.OPEN
        point.face, point.defect = data["face"], data["defect"]
        point.note, point.method = data.get("note", ""), ""
        point.spots = data.get("spots", [])
    elif action == "DEAD_CAVITY" and status != Status.DEAD:
        if status != Status.OPEN:
            point.face, point.defect = data.get("face", "下模"), data.get("defect", "其他")
        point.spots = data.get("spots", point.spots if status == Status.OPEN else [])
        point.note, point.method = data.get("note") or (point.note if status == Status.OPEN else ""), ""
        point.status = Status.DEAD
    elif action == "EDIT" and status in (Status.OPEN, Status.DEAD, Status.FIXED):
        point.face = data.get("face", point.face)
        point.defect = data.get("defect", point.defect)
        point.note = data.get("note", point.note)
        point.spots = data.get("spots", point.spots)
        if status == Status.FIXED:
            point.method = data.get("method", point.method)
    elif action == "FINISH" and status == Status.OPEN:
        point.status, point.method = Status.FIXED, data.get("method", "")
        point.repairs += 1
    elif action == "REOPEN" and status == Status.FIXED:
        point.status, point.method = Status.OPEN, ""
        point.repairs -= 1
    elif ((action == "DELETE" and status in (Status.OPEN, Status.FIXED))
          or (action == "RELEASE" and status == Status.DEAD)):
        if status == Status.FIXED:
            point.repairs -= 1
        point.status = Status.CLEAR
        point.face = point.defect = point.method = ""
        point.note = data.get("note", "")
        point.spots = []
    elif action == "UNDO" and point.pk:
        last = next(point_events(diagram, point.code, include_mounts=False), None)
        if not last or last.action == "UNDO":
            raise ValidationError("该孔没有可撤回的操作。")
        if last.before["status"] == Status.DEAD and not user.is_superuser:
            raise PermissionDenied("仅管理员可撤回死定点解除。")
        previous = {"spots": [], **last.before}
        for field in POINT_FIELDS:
            if field != "code":
                setattr(point, field, previous[field])
    else:
        raise ValidationError(f"{point.code} 当前状态不能执行此操作，请重新核对。")
    point.save()
    diagram.events.create(code=point.code, action=action, actor=user, before=before,
                          after={**point_state(point), "number": number})


@transaction.atomic
def apply_command(mold_id, user, data):
    mold = get_object_or_404(MoldAsset.objects.select_for_update(), pk=mold_id, is_active=True)
    diagram = CavityMap.objects.select_for_update().filter(mold=mold).first()
    if data["revision"] != (diagram.revision if diagram else 0):
        raise ValidationError("图面已由其他操作更新，请刷新后重新核对。")
    if data["action"] == "LAYOUT":
        diagram = save_layout(diagram, mold, user, data, remap_rows=data.get("remap_rows", False))
    else:
        if not diagram:
            raise ValidationError("请先建立穴位图。")
        codes = data["codes"]
        numbers = {code: i for i, code in enumerate(coordinates(diagram.layout), 1)}
        if not codes or len(set(codes)) != len(codes) or set(codes) - numbers.keys():
            raise ValidationError("请选择有效且不重复的孔位。")
        existing = {p.code: p for p in diagram.points.filter(code__in=codes)}
        for code in codes:
            point = existing.get(code) or CavityPoint(diagram=diagram, code=code)
            change_point(diagram, point, data, user, numbers[code])
        diagram.revision += 1
        diagram.save(update_fields=["revision", "updated_at"])
    return report(diagram, mold, user)


class MountConfirmationRequired(Exception):
    def __init__(self, payload):
        self.payload = payload


def check_mount(mold, user, confirmation, machine_id, run=None):
    """Called inside the transaction holding the physical mold lock."""
    diagram = CavityMap.objects.select_for_update().filter(mold=mold).first()
    if not diagram:
        return
    opened = {p.code: point_state(p) for p in diagram.points.filter(status=Status.OPEN)}
    if not opened:
        return
    try:
        approved = signing.loads(confirmation or "", salt="molds.mount", max_age=600)
    except signing.BadSignature:
        approved = None
    if approved != [user.pk, mold.pk, diagram.revision]:
        raise MountConfirmationRequired(report(diagram, mold, user, mounting=True))
    snapshot = {
        "mold_id": mold.pk, "asset_code": mold.asset_code, "machine_id": machine_id,
        "run_id": run.pk if run else None, "revision": diagram.revision, "layout": diagram.layout,
        "points": [{**opened[code], "number": i} for i, code in enumerate(coordinates(diagram.layout), 1)
                   if code in opened],
    }
    event = diagram.events.create(action="MOUNT", actor=user, after=snapshot)
    diagram.revision += 1
    diagram.save(update_fields=["revision", "updated_at"])
    if run:
        from production.models import ProductionRecordAudit
        ProductionRecordAudit.objects.create(
            run=run, action=ProductionRecordAudit.Action.UPDATED, changed_by=user, reason="紧急带病上模",
            after={"mount_confirmation": snapshot, "cavity_event_id": event.pk,
                   "confirmed_at": event.created_at.isoformat()},
        )
