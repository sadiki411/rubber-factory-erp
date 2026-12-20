import io
import json
import secrets
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from erp.permissions import DISPATCH_READONLY_GROUP_NAME


class ProvisionTests(TestCase):
    def provision(self, data):
        output = io.StringIO()
        with patch("sys.stdin", io.StringIO(json.dumps(data))):
            call_command("create_dispatch_reader", stdout=output)
        return output.getvalue()

    def test_new_user_only_no_escalation_or_output_of_credentials(self):
        password = secrets.token_urlsafe(24)
        data = {"username": "isolated_reader", "encoded": make_password(password)}
        message = self.provision(data)
        for value in (password, data["username"], data["encoded"]):
            self.assertNotIn(value, message)
        user = get_user_model().objects.get(username=data["username"])
        self.assertTrue(user.check_password(password))
        self.assertTrue(user.is_active)
        self.assertFalse(user.is_superuser or user.is_staff or user.user_permissions.exists())
        self.assertEqual(list(user.groups.values_list("name", flat=True)), [DISPATCH_READONLY_GROUP_NAME])
        with self.assertRaises(CommandError):
            self.provision({**data, "encoded": make_password(secrets.token_urlsafe(24))})
        user.refresh_from_db()
        self.assertTrue(user.check_password(password))
        self.assertTrue(self.client.login(username=user.username, password=password))
        payload = self.client.get("/api/auth/session/").json()["user"]
        self.assertTrue(payload["read_only"] and payload["dispatch_readonly"])
        self.assertFalse(payload["can_manage_business"])

    def test_refuses_malformed_input_and_overprivileged_group(self):
        data = {"username": "isolated_reader", "encoded": make_password(secrets.token_urlsafe(24))}
        for extra in ({"encoded": ""}, {"is_staff": True}, {"username": ""}):
            with self.assertRaises(CommandError):
                self.provision({**data, **extra})
        group = Group.objects.get(name=DISPATCH_READONLY_GROUP_NAME)
        group.permissions.add(Permission.objects.first())
        with self.assertRaises(CommandError):
            self.provision(data)
        self.assertFalse(get_user_model().objects.filter(username=data["username"]).exists())
