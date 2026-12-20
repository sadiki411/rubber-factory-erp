"""Create a new, non-privileged dispatch user from a protected input stream."""
import json
import re
import sys

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import PBKDF2PasswordHasher
from django.contrib.auth.models import Group
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from erp.permissions import DISPATCH_READONLY_GROUP_NAME, can_manage_business, is_dispatch_readonly, is_read_only_user


class Command(BaseCommand):
    help = "通过标准输入读取新用户名和 Django 加盐密码摘要。仅新建派工专号，不修改已有账号。"

    @transaction.atomic
    def handle(self, *args, **options):
        try:
            data = json.loads(sys.stdin.read(1024))
            name, encoded = data["username"], data["encoded"]
            hasher = PBKDF2PasswordHasher()
            valid = (
                set(data) == {"username", "encoded"}
                and re.fullmatch(r"[a-z][a-z0-9_]{5,31}", name)
                and re.fullmatch(r"pbkdf2_sha256\$[0-9]{6,8}\$[a-zA-Z0-9]{20,32}\$[a-zA-Z0-9+/]{43}=", encoded)
                and hasher.decode(encoded)["iterations"] == hasher.iterations
            )
        except (ValueError, KeyError, TypeError):
            valid = False
        if not valid:
            raise CommandError("建号输入无效，未写入。")
        users = get_user_model().objects
        if users.filter(username__iexact=name).exists():
            raise CommandError("该登录名已存在，未做任何更改。")
        group = Group.objects.get(name=DISPATCH_READONLY_GROUP_NAME)
        if group.permissions.exists():
            raise CommandError("专组已有额外授权，已停止建号。")
        user = users.create(username=name, password=encoded, first_name="品检房平板",
                            is_active=True, is_staff=False, is_superuser=False)
        user.groups.add(group)
        if (not is_dispatch_readonly(user) or not is_read_only_user(user) or can_manage_business(user)
                or user.groups.count() != 1 or user.user_permissions.exists()):
            raise CommandError("权限核验未通过，本次建号已回滚。")
        self.stdout.write("新建派工专号成功，仅现场只读及人工派工权限。")
