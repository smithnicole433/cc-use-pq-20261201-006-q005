from lessonpass import merging

from support import DeskCase, NEXT_PIN, OTHER, PIN, SITE

SECOND_REVIEWER = "review02"
SECOND_REVIEWER_PASSWORD = "sample second reviewer 4"


class IdentityMerge(DeskCase):
    """同一学员在两个阅读点各登记一张卡，经双方确认后归并为一种身份。"""

    def setUp(self):
        super().setUp()
        self.owner.call(
            "staff/create", username=SECOND_REVIEWER, name="复核员丙",
            password=SECOND_REVIEWER_PASSWORD,
        )
        for site in (SITE, OTHER):
            self.owner.call("staff/assign", username=SECOND_REVIEWER, site=site, role="reviewer")
        secret = self.api.call(
            "staff/login", username=SECOND_REVIEWER, password=SECOND_REVIEWER_PASSWORD,
        )["staff_session"]
        self.confirmer = self.api.as_staff(secret)

    def enrolled(self, site, reference):
        result = self.review.call(
            "intake/import", site=site, entries=[{"reference": reference, "name": "小禾"}],
        )
        return result["entries"][0]["member"]

    def propose(self, a, b, *, keep, site=SITE, counterpart_site=OTHER):
        return self.review.call(
            "merges/propose", site=site, member_id=a["member_id"],
            counterpart_site=counterpart_site, counterpart_id=b["member_id"],
            kept_member_id=keep["member_id"],
        )

    def confirm(self, proposal):
        return self.confirmer.call("merges/confirm", merge_id=proposal["merge_id"])

    def actions(self, subject, site):
        return [
            event["action"]
            for event in self.review.call("audit/list", site=site, subject=subject)["events"]
        ]

    def test_pending_pickup_and_namesake_survive_merge(self):
        source = self.enrolled(SITE, "sheet-01")
        alias = self.enrolled(OTHER, "sheet-02")
        namesake = self.review.call("roster/create", site=SITE, name="小禾")
        self.assertEqual({source["badge"], alias["badge"], namesake["badge"]}.__len__(), 3)

        site_terminal, site_device = self.terminal(SITE)
        other_terminal, other_device = self.terminal(OTHER)
        self.activate(site_terminal, site_device, source)
        source_seat, _ = self.login(site_device, source)
        source_seat.call("member/logout")
        namesake = self.activate(site_terminal, site_device, namesake)
        namesake_seat, _ = self.login(site_device, namesake)

        pending = self.submit(alias, other_terminal)
        voucher = self.approve(pending)  # 归并前原处已有待领码
        self.assertEqual("approved", voucher["state"])

        proposal = self.propose(source, alias, keep=source)
        self.assertEqual("proposed", proposal["state"])
        done = self.confirm(proposal)
        self.assertEqual(source["member_id"], done["kept_member_id"])
        self.assertEqual(source["badge"], done["kept_badge"])
        self.assertEqual(alias["member_id"], done["closed_member_id"])
        self.assertEqual([OTHER], done["transferred_sites"])
        self.assertEqual("retained", done["credential"])
        self.assertFalse(done["credential_held"])
        self.assertEqual([], done["restrictions"])

        # 保留的主身份口令未重置，来源点今后也能用它登录。
        other_seat, _ = self.login(other_device, source)
        self.assertEqual(OTHER, other_seat.call("member/profile")["site"])
        other_seat.call("member/logout")
        # 未领许可既不能给原卡，也不能给归并后的身份直接发证。
        self.error("identity_unavailable", other_device, "member/collect",
                   code=voucher["pickup_code"], badge=alias["badge"], next_pin=NEXT_PIN)
        # 被关闭的原卡连同原口令停止认证。
        challenge = other_device.call("member/begin")["challenge"]
        self.error("identity_unavailable", other_device, "member/login", challenge=challenge,
                   badge=alias["badge"], pin=PIN)
        # 保留的主身份本身不能拿这张未领许可来发证。
        fresh = self.submit(source, other_terminal, "recovery")
        self.assertNotEqual(pending["permit_id"], fresh["permit_id"])
        self.assertEqual("submitted", fresh["state"])
        self.assertEqual("cancelled", self.review.call(
            "permits/list", site=OTHER, state="cancelled")["permits"][0]["state"])
        # 另一名同名学员继续正常使用。
        self.assertEqual(namesake["member_id"], namesake_seat.call("member/profile")["member_id"])

        # 来源查询：两条入册来源都还在，并指向保留的主身份。
        left = self.review.call("intake/find", site=SITE, reference="sheet-01")
        self.assertEqual(source["member_id"], left["member_id"])
        self.assertEqual(source["member_id"], left["identity_member_id"])
        right = self.review.call("intake/find", site=OTHER, reference="sheet-02")
        self.assertEqual(alias["member_id"], right["member_id"])
        self.assertEqual(source["member_id"], right["identity_member_id"])
        self.assertFalse(right["member"]["registered"])
        self.assertTrue(right["member"]["merged"])
        roster = self.clerk.call("roster/list", site=OTHER)
        entries = {item["member_id"]: item for item in roster["members"]}
        self.assertTrue(entries[source["member_id"]]["registered"])
        self.assertFalse(entries[alias["member_id"]]["registered"])
        self.assertEqual(source["member_id"], entries[alias["member_id"]]["identity_member_id"])
        # 归并前实际办过的审批仍按原身份追查，编号与办事人不变。
        history = {
            item["permit_id"]: item
            for item in self.review.call("permits/list", site=OTHER)["permits"]
            if item["state"] == "cancelled"
        }
        self.assertIn(pending["permit_id"], history)
        self.assertEqual("clerk01", history[pending["permit_id"]]["requested_by"])
        self.assertEqual(alias["member_id"], history[pending["permit_id"]]["member_id"])
        self.assertEqual(
            {
                "member_registered", "permit_submitted", "permit_approved", "permit_cancelled",
                "merge_awaiting_confirmation", "merged_card_login_rejected", "member_merged",
            },
            set(self.actions(alias["member_id"], OTHER)),
        )
        self.assertNotIn("merge_confirmed", self.actions(alias["member_id"], OTHER))
        self.assertIn("merge_proposed", self.actions(source["member_id"], SITE))
        self.assertIn("merge_confirmed", self.actions(source["member_id"], OTHER))
        self.assertIn("merge_confirmed", self.actions(source["member_id"], SITE))

    def test_hold_after_merge_confirmation_keeps_protection(self):
        source = self.enrolled(SITE, "sheet-01")
        alias = self.enrolled(OTHER, "sheet-02")
        self.owner.call("roster/link", site=OTHER, member_id=source["member_id"])
        site_terminal, site_device = self.terminal(SITE)
        other_terminal, other_device = self.terminal(OTHER)
        self.activate(site_terminal, site_device, source)
        self.activate(other_terminal, other_device, alias)
        alias_seat, _ = self.login(other_device, alias)
        source_seat, _ = self.login(site_device, source)

        # 先挂失，后确认。
        held = self.review.call("roster/hold", site=OTHER, member_id=alias["member_id"], reason="报告遗失")
        self.assertTrue(held["credential_held"])
        self.assertEqual(1, self.review.call("sites/workload", site=OTHER)["roster"]["held"])
        proposal = self.propose(source, alias, keep=source)
        done = self.confirm(proposal)
        self.assertTrue(done["credential_held"])
        self.assertEqual("held", done["credential"])
        restrictions = done["restrictions"]
        self.assertEqual(1, len(restrictions))
        self.assertEqual(alias["badge"], restrictions[0]["badge"])
        self.assertEqual("closed_card", restrictions[0]["card"])
        self.assertEqual([OTHER], restrictions[0]["sites"])
        self.assertEqual(source["member_id"], restrictions[0]["identity_member_id"])

        # 原卡与原席位结束；保留的主身份受同一保护，不能借归并登入。
        self.error("identity_unavailable", alias_seat, "member/profile")
        self.error("identity_unavailable", source_seat, "member/profile")
        self.error("identity_unavailable", site_device, "member/login", badge=source["badge"], pin=PIN,
                   challenge=site_device.call("member/begin")["challenge"])
        detail = self.review.call("merges/show", site=SITE, merge_id=done["merge_id"])
        self.assertEqual(done, detail["result"])
        self.assertFalse(detail["members"]["counterpart"]["activated"])
        self.assertTrue(detail["members"]["member"]["credential_held"])
        # 有权限的人在各点名册和归并结果上都能看到尚未解决的凭据限制。
        roster = self.review.call("roster/list", site=OTHER)
        kept = [item for item in roster["members"] if item["member_id"] == source["member_id"]][0]
        self.assertTrue(kept["credential_held"])
        shown = self.confirmer.call("merges/show", site=OTHER, merge_id=done["merge_id"])
        self.assertEqual(restrictions, shown["result"]["restrictions"])
        # 保护不能靠为旧卡再办申请解除。
        self.error("member_already_merged", self.clerk, "permits/create", site=OTHER,
                   member_id=alias["member_id"], terminal_id=other_terminal["terminal_id"],
                   kind="recovery", reason="试图为旧卡办证")
        # 保留的主身份仍可按现有补发流程重新授权。
        voucher = self.approve(self.submit(source, other_terminal, "recovery"))
        self.collect(other_device, source, voucher, NEXT_PIN)
        login, _ = self.login(other_device, source, NEXT_PIN)
        self.assertEqual(source["member_id"], login.call("member/profile")["member_id"])

    def test_confirmation_retry_and_intake_replay_do_not_recreate(self):
        source = self.enrolled(SITE, "sheet-01")
        alias = self.enrolled(OTHER, "sheet-02")
        terminal, device = self.terminal(SITE)
        self.activate(terminal, device, source)
        proposal = self.propose(source, alias, keep=source)
        done = self.confirm(proposal)
        retry = self.confirm(proposal)
        self.assertEqual(done, retry)
        self.assertEqual(1, len(self.review.call("merges/list", site=OTHER, state="confirmed")["merges"]))
        self.assertEqual(
            [OTHER],
            [site for site in done["kept_sites"] if site == OTHER],
        )
        before = self.review.call("audit/list", site=OTHER)["through"]
        self.confirm(proposal)
        self.assertEqual(before, self.review.call("audit/list", site=OTHER)["through"])
        # 旧入册批次重送不再创建被关闭的那个人。
        replay_source = self.review.call(
            "intake/import", site=SITE, entries=[{"reference": "sheet-01", "name": "小禾"}],
        )
        replay_alias = self.review.call(
            "intake/import", site=OTHER, entries=[{"reference": "sheet-02", "name": "小禾"}],
        )
        self.assertEqual(0, replay_source["created_count"])
        self.assertEqual(0, replay_alias["created_count"])
        self.assertEqual(source["member_id"], replay_source["entries"][0]["member"]["member_id"])
        self.assertEqual(alias["member_id"], replay_alias["entries"][0]["member"]["member_id"])
        self.assertEqual(source["member_id"], replay_alias["entries"][0]["member"]["identity_member_id"])
        with self.lab.store.transaction() as tx:
            names = tx.rows("SELECT member_id FROM member WHERE display_name='小禾'")
        self.assertEqual(2, len(names))
        self.error("member_already_merged", self.review, "merges/propose", site=OTHER,
                   member_id=alias["member_id"], counterpart_site=SITE, counterpart_id=source["member_id"],
                   kept_member_id=source["member_id"])
        self.error("member_already_merged", self.clerk, "permits/create", site=OTHER,
                   member_id=alias["member_id"], terminal_id=terminal["terminal_id"],
                   kind="recovery", reason="旧卡不应再收到申请")

    def test_conflicting_site_eligibility_is_not_silently_overridden(self):
        source = self.enrolled(SITE, "sheet-01")
        alias = self.enrolled(OTHER, "sheet-02")
        self.owner.call("roster/link", site=OTHER, member_id=source["member_id"])
        self.review.call("roster/availability", site=OTHER, member_id=source["member_id"], enabled=False)
        proposal = self.propose(source, alias, keep=source)
        error = self.error("merge_eligibility_conflict", self.confirmer, "merges/confirm",
                           merge_id=proposal["merge_id"])
        self.assertIn(OTHER, error.message)
        # 较新的那条不会自动覆盖，申请保持待确认。
        entries = {
            item["member_id"]: item
            for item in self.review.call("roster/list", site=OTHER)["members"]
        }
        self.assertFalse(entries[source["member_id"]]["registered"])
        self.assertTrue(entries[alias["member_id"]]["registered"])
        self.assertEqual("proposed", self.review.call(
            "merges/show", site=OTHER, merge_id=proposal["merge_id"])["state"])
        # 该点明确保留停用的报名关系后，确认才成立。
        self.review.call("roster/availability", site=OTHER, member_id=alias["member_id"], enabled=False)
        done = self.confirm(proposal)
        self.assertEqual(source["member_id"], done["kept_member_id"])
        self.assertNotIn(OTHER, done["transferred_sites"])
        with self.lab.store.transaction() as tx:
            kept = tx.one(
                "SELECT enabled FROM registration WHERE site=? AND member_id=?",
                (OTHER, source["member_id"]),
            )
            closed = tx.one(
                "SELECT enabled FROM registration WHERE site=? AND member_id=?",
                (OTHER, alias["member_id"]),
            )
        self.assertEqual(0, kept["enabled"])
        self.assertEqual(0, closed["enabled"])
        self.assertEqual([OTHER], [site for site in done["kept_sites"] if site == OTHER])

    def test_only_counterpart_site_confirms_and_confirmation_is_expiring(self):
        source = self.enrolled(SITE, "sheet-01")
        alias = self.enrolled(OTHER, "sheet-02")
        proposal = self.propose(source, alias, keep=alias)
        # 发起点的复核员不能自行确认。
        self.error("separate_reviewer_required", self.review, "merges/confirm",
                   merge_id=proposal["merge_id"])
        self.assertEqual([proposal["merge_id"]], [
            item["merge_id"]
            for item in self.review.call("merges/list", site=SITE, state="proposed")["merges"]
        ])
        self.lab.clock.advance(merging.REQUEST_AGE)
        expired = self.error("merge_expired", self.confirmer, "merges/confirm",
                             merge_id=proposal["merge_id"], status=410)
        self.assertEqual("merge_expired", expired.code)
        self.assertEqual("expired", self.review.call(
            "merges/show", site=OTHER, merge_id=proposal["merge_id"])["state"]
        )
        self.assertFalse(self.review.call(
            "intake/find", site=OTHER, reference="sheet-02")["member"]["activated"])
        self.assertEqual("expired", self.review.call(
            "merges/list", site=SITE, state="expired")["merges"][0]["state"])
        fresh = self.propose(source, alias, keep=alias)
        done = self.confirm(fresh)
        self.assertEqual(alias["member_id"], done["kept_member_id"])
        self.assertEqual([SITE], done["transferred_sites"])


if __name__ == "__main__":
    import unittest
    unittest.main()
