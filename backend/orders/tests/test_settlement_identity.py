from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from quality.models import QualityOrder

from orders.models import BusinessImportBatch, ProductSpecification
from orders.settlement_identity import resolve_identities
from orders.settlement_parser import StatementRow


def line(**changes):
    fields = dict(
        month="2027-02", code="00000031", order_no="99-Z009-9900000001", item_no="1",
        project="ZZ-TEST-M0001-A001", spec="TEST-S", material="M0001",
        row=2, quantity=42, price=Decimal("8.888888"),
    )
    fields.update(changes)
    fields.setdefault("full_name", f"{fields['project']}/{fields['spec']}")
    return StatementRow(**fields)


class SettlementIdentityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("synthetic-matcher")
        cls.contact = BusinessImportBatch.objects.create(
            source_type=BusinessImportBatch.SourceType.FACTORY_WORK_CONTACT,
            created_by=cls.user,
        )
        cls.product = ProductSpecification.objects.create(
            customer_product_no=line().full_name, specification=line().spec, material=line().material,
        )

    def order(self, **changes):
        fields = dict(
            created_by=self.user, order_no=line().order_no, item_no="1", order_quantity=42,
            specification=line().spec, material=line().material, source_batch=self.contact,
            product_specification=self.product, source_system="测试协力商",
        )
        return QualityOrder.objects.create(**{**fields, **changes})

    def assert_isolated(self, rows, reason):
        result = resolve_identities(rows)
        self.assertEqual(set(result), {(r.month, r.code) for r in rows})
        for match in result.values():
            self.assertIsNone(match.product_id)
            self.assertEqual(match.evidence, "")
            self.assertIn(reason, match.reason)

    def test_evidence_precedence_is_per_month_deduplicated_and_order_independent(self):
        first = self.order()
        second = self.order(item_no="2")
        third = self.order(item_no="3")
        self.order(item_no="4")
        rows = [
            line(item_no="2"), line(), line(), line(item_no="99"),
            line(month="2027-01", item_no="5"), line(month="2027-03", item_no="3"),
        ]
        with self.assertNumQueries(2):
            result = resolve_identities(reversed(rows))
        self.assertEqual(result, resolve_identities(rows))
        jan, feb, mar = [result[f"2027-0{i}", line().code] for i in range(1, 4)]
        self.assertEqual({m.product_id for m in result.values()}, {self.product.pk})
        self.assertEqual((jan.evidence, jan.order_ids), ("OTHER_MONTH_ORDER", (first.pk, second.pk, third.pk)))
        self.assertEqual((feb.evidence, feb.order_ids), ("SAME_MONTH_ORDER", (first.pk, second.pk)))
        self.assertEqual((mar.evidence, mar.order_ids), ("SAME_MONTH_ORDER", (third.pk,)))

    def test_unique_full_name_needs_same_customer_and_physical_order_evidence(self):
        self.order(item_no="4", source_system="艾斯霖", source_batch=None)
        self.order(item_no="5", material="M002")
        self.order(item_no="6", source_batch=None)
        self.assert_isolated([line()], "缺少")
        other = self.order(item_no="01", source_system="翔邦", source_batch=None)
        match = resolve_identities([line()])[line().month, line().code]
        self.assertEqual((match.product_id, match.evidence, match.order_ids),
                         (self.product.pk, "CUSTOMER_PRODUCT", (other.pk,)))

    def test_same_spec_and_material_cannot_substitute_for_different_projects(self):
        a = self.order()
        b_line = line(project="ZZ-TEST-M0001-B002", code="00000032", item_no="2")
        self.assert_isolated([b_line], "未找到")
        b = ProductSpecification.objects.create(
            customer_product_no=b_line.full_name, specification=b_line.spec, material=b_line.material,
        )
        self.order(item_no="2", product_specification=b)
        result = resolve_identities([line(), b_line])
        self.assertEqual(result[line().month, line().code].order_ids, (a.pk,))
        self.assertEqual(result[b_line.month, b_line.code].product_id, b.pk)

    def test_multiple_linked_products_block_all_months_even_if_second_number_is_blank(self):
        self.order()
        blank = ProductSpecification.objects.create(specification=line().spec, material=line().material)
        self.order(item_no="2", product_specification=blank)
        self.assert_isolated([line(), line(month="2027-03", item_no="2")], "多个产品档案")
        self.assert_isolated([line(item_no="2")], "档案不一致")

    def test_full_number_ambiguity_or_inactive_product_never_uses_spec_fallback(self):
        self.order()
        self.product.is_active = False
        self.product.save()
        self.assert_isolated([line()], "停用")
        ProductSpecification.objects.create(
            customer_product_no=line().full_name.lower(), specification=line().spec, material=line().material,
        )
        self.assert_isolated([line()], "多个产品档案")

    def test_factory_project_and_separate_spec_require_both_plus_customer_evidence(self):
        ProductSpecification.objects.filter(pk=self.product.pk).update(customer_product_no=line().project)
        self.assert_isolated([line()], "缺少")
        order = self.order()
        direct = resolve_identities([line()])[line().month, line().code]
        self.assertEqual((direct.product_id, direct.order_ids), (self.product.pk, (order.pk,)))
        fallback = resolve_identities([line(item_no="2")])[line().month, line().code]
        self.assertEqual((fallback.product_id, fallback.evidence), (self.product.pk, "CUSTOMER_PRODUCT"))
        self.assert_isolated([line(spec="TEST")], "不一致")
        self.assert_isolated([line(material="M002")], "不一致")
        self.assert_isolated([line(project="ZZ-TEST-M0001")], "未找到")

    def test_project_only_and_project_with_spec_cannot_resolve_to_two_products(self):
        self.order()
        ProductSpecification.objects.create(
            customer_product_no=line().project, specification=line().spec, material=line().material,
        )
        self.assert_isolated([line(), line(month="2027-03")], "多个产品档案")

    def test_direct_wrong_or_unknown_customer_prevents_other_order_fallback(self):
        self.order(item_no="2")
        order = self.order(source_system="艾斯霖")
        self.assert_isolated([line()], "归属")
        QualityOrder.objects.filter(pk=order.pk).update(source_batch=None)
        self.assert_isolated([line()], "归属")
        QualityOrder.objects.filter(pk=order.pk).update(source_system="测试协力商")
        self.assert_isolated([line()], "归属")

    def test_unlinked_item_and_physical_disagreements_prevent_fallback(self):
        self.order(item_no="2")
        direct = self.order(product_specification=None)
        self.assert_isolated([line()], "未关联")
        direct.product_specification = self.product
        direct.specification = "TEST"
        direct.save()
        self.assert_isolated([line()], "不一致")
        self.assert_isolated([line(material="M002")], "不一致")

    def test_cross_month_identity_change_and_same_item_multiple_codes_are_isolated(self):
        self.order()
        self.assert_isolated([line(), line(month="2027-01", spec="TEST")], "不同项目")
        self.assert_isolated([line(), line(month="2027-01", code="00000032")], "多个结算编号")
        self.assert_isolated([line(project="ZZ-TEST-M0001", full_name=line().full_name)], "完整项目号")
