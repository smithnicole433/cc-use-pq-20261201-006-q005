from __future__ import annotations

import json
from sqlite3 import Row

from . import audit, crypto, desk, directory, sessions
from .protocol import conflict, expired, missing
from .sessions import StaffActor
from .storage import Transaction

REQUEST_AGE = 30 * 60


def _member(tx: Transaction, member_id: str) -> Row:
    row = tx.one(
        "SELECT member_id, display_name, badge, epoch, held, merged_into FROM member WHERE member_id=?",
        (member_id,),
    )
    if row is None:
        raise missing("学员")
    return row


def _registration(tx: Transaction, site: str, member_id: str) -> Row | None:
    return tx.one(
        "SELECT site, enabled, revision FROM registration WHERE site=? AND member_id=?",
        (site, member_id),
    )


def _sites(tx: Transaction, member_id: str) -> list[dict]:
    rows = tx.rows(
        "SELECT site, enabled FROM registration WHERE member_id=? ORDER BY site", (member_id,),
    )
    return [{"site": row["site"], "enabled": bool(row["enabled"])} for row in rows]


def _card(tx: Transaction, member_id: str) -> dict:
    row = _member(tx, member_id)
    return {
        "member_id": row["member_id"],
        "display_name": row["display_name"],
        "badge": row["badge"],
        "activated": row["epoch"] > 0,
        "credential_held": bool(row["held"]),
        "merged_into": row["merged_into"],
        "registrations": _sites(tx, member_id),
    }


def _cards(tx: Transaction, member_id: str, counterpart_id: str) -> dict:
    return {
        "member": _card(tx, member_id),
        "counterpart": _card(tx, counterpart_id),
    }


def _parse(row: Row) -> dict:
    view = {
        "merge_id": row["merge_id"],
        "site": row["site"],
        "member_id": row["member_id"],
        "counterpart_site": row["counterpart_site"],
        "counterpart_id": row["counterpart_id"],
        "kept_member_id": row["kept_member_id"],
        "state": row["state"],
        "requested_by": row["requested_by"],
        "confirmed_by": row["confirmed_by"],
        "created_at": row["created_at"],
        "expires_at": row["expires_at"],
        "confirmed_at": row["confirmed_at"],
        "updated_at": row["updated_at"],
    }
    view["result"] = json.loads(row["result"]) if row["result"] is not None else None
    return view


def _fetch(tx: Transaction, merge_id: str) -> Row:
    row = tx.one("SELECT * FROM merge_request WHERE merge_id=?", (merge_id,))
    if row is None:
        raise missing("归并申请")
    return row


def _expire(tx: Transaction, row: Row) -> bool:
    if row["state"] != "proposed" or row["expires_at"] > tx.now:
        return False
    tx.execute(
        "UPDATE merge_request SET state='expired', updated_at=? WHERE merge_id=?",
        (tx.now, row["merge_id"]),
    )
    detail = {"merge_id": row["merge_id"], "counterpart_site": row["counterpart_site"]}
    audit.record(
        tx, "merge_expired", actor="system", subject=row["member_id"], site=row["site"],
        detail=detail,
    )
    if row["counterpart_site"] != row["site"]:
        audit.record(
            tx, "merge_expired", actor="system", subject=row["counterpart_id"],
            site=row["counterpart_site"], detail=detail,
        )
    return True


def _open_for(tx: Transaction, member_id: str) -> bool:
    return tx.one(
        "SELECT 1 FROM merge_request WHERE state='proposed' AND expires_at>? "
        "AND (member_id=? OR counterpart_id=?)",
        (tx.now, member_id, member_id),
    ) is not None


def propose(
    tx: Transaction,
    actor: StaffActor,
    *,
    site: str,
    member_id: str,
    counterpart_site: str,
    counterpart_id: str,
    kept_member_id: str,
) -> dict:
    actor.role(tx, site, "reviewer")
    if not directory.get_site(tx, counterpart_site)["enabled"]:
        raise conflict("site_disabled", "教学点暂不可用")
    if member_id == counterpart_id:
        raise conflict("merge_same_member", "归并需要两张不同的学员卡")
    if kept_member_id not in {member_id, counterpart_id}:
        raise conflict("merge_keep_invalid", "保留的学员号必须是参与归并的两张卡之一")
    member = _member(tx, member_id)
    counterpart = _member(tx, counterpart_id)
    if member["merged_into"] is not None or counterpart["merged_into"] is not None:
        raise conflict("member_already_merged", "学员卡已经归并，不能重复发起")
    if _registration(tx, site, member_id) is None:
        raise missing("发起点的名册资格")
    if _registration(tx, counterpart_site, counterpart_id) is None:
        raise missing("对点的名册资格")
    if _open_for(tx, member_id) or _open_for(tx, counterpart_id):
        raise conflict("merge_already_open", "其中一张卡已有尚未确认的归并申请")
    merge_id = crypto.random_id()
    tx.execute(
        "INSERT INTO merge_request(merge_id, site, member_id, counterpart_site, counterpart_id, "
        "kept_member_id, state, requested_by, created_at, expires_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?, ?, ?, ?)",
        (merge_id, site, member_id, counterpart_site, counterpart_id, kept_member_id,
         actor.username, tx.now, tx.now + REQUEST_AGE, tx.now),
    )
    detail = {"merge_id": merge_id, "site": site, "member_id": member_id, "kept_member_id": kept_member_id}
    audit.record(
        tx, "merge_proposed", actor=actor.username, subject=member_id, site=site, detail=detail,
    )
    if counterpart_site != site:
        audit.record(
            tx, "merge_awaiting_confirmation", actor="system", subject=counterpart_id,
            site=counterpart_site,
            detail={**detail, "counterpart_site": counterpart_site, "counterpart_id": counterpart_id},
        )
    return {**_parse(_fetch(tx, merge_id)), "members": _cards(tx, member_id, counterpart_id)}


def _eligibility_conflicts(tx: Transaction, kept_id: str, closed_id: str) -> list[dict]:
    conflicts = []
    for closed in tx.rows(
        "SELECT site, enabled FROM registration WHERE member_id=? AND enabled=1 ORDER BY site",
        (closed_id,),
    ):
        kept = _registration(tx, closed["site"], kept_id)
        if kept is not None and bool(kept["enabled"]) != bool(closed["enabled"]):
            conflicts.append({
                "site": closed["site"],
                "kept_enabled": bool(kept["enabled"]),
                "closed_enabled": bool(closed["enabled"]),
            })
    return conflicts


def _restrictions(tx: Transaction, kept: Row, closed: Row) -> list[dict]:
    """列出尚未结案的凭据限制，并带上归并后会承接它的身份。"""
    restrictions = []
    for role, row in (("retained_card", kept), ("closed_card", closed)):
        if not row["held"]:
            continue
        restrictions.append({
            "member_id": row["member_id"],
            "identity_member_id": kept["member_id"],
            "badge": row["badge"],
            "card": role,
            "state": "credential_held",
            "sites": [item["site"] for item in _sites(tx, row["member_id"])],
        })
    return restrictions


def _confirmed_or_retry(tx: Transaction, row: Row) -> dict | None:
    """确认重试只返回既有结果，不再改动任何关联；两边不再成立时按冲突处理。"""
    if row["state"] != "confirmed":
        return None
    kept_id = row["kept_member_id"]
    closed_id = row["counterpart_id"] if kept_id == row["member_id"] else row["member_id"]
    closed = _member(tx, closed_id)
    kept = _member(tx, kept_id)
    if closed["merged_into"] != kept_id or kept["merged_into"] is not None:
        raise conflict("merge_superseded", "该归并关系已被后续经办改写，请查询最新状态")
    return _parse(row)["result"]


def confirm(tx: Transaction, actor: StaffActor, *, merge_id: str) -> dict:
    row = _fetch(tx, merge_id)
    if row["requested_by"] == actor.username:
        raise conflict("separate_reviewer_required", "发起与确认必须由不同人员完成")
    actor.role(tx, row["counterpart_site"], "reviewer")
    retried = _confirmed_or_retry(tx, row)
    if retried is not None:
        return retried
    if _expire(tx, row):
        raise expired("merge_expired", "归并申请已经过期，请重新发起")
    if row["state"] != "proposed":
        raise conflict("merge_not_proposed", "归并申请已不能确认")
    member = _member(tx, row["member_id"])
    counterpart = _member(tx, row["counterpart_id"])
    if member["merged_into"] is not None or counterpart["merged_into"] is not None:
        raise conflict("member_already_merged", "学员卡已经被其他归并关闭")
    kept_id = row["kept_member_id"]
    closed_id = row["counterpart_id"] if kept_id == row["member_id"] else row["member_id"]
    conflicts = _eligibility_conflicts(tx, kept_id, closed_id)
    if conflicts:
        sites = "、".join(item["site"] for item in conflicts)
        raise conflict(
            "merge_eligibility_conflict",
            f"{sites} 的名册资格状态互相冲突，请先在该点明确保留哪一项后再确认",
        )
    kept = _member(tx, kept_id)
    closed = _member(tx, closed_id)
    restrictions = _restrictions(tx, kept, closed)

    ended_closed = sessions.close_seats(tx, "member_merged", member_id=closed_id)
    cancelled_closed = desk.cancel_scope(tx, "member_merged", actor=actor.username, member_id=closed_id)
    transferred = []
    for registration in tx.rows(
        "SELECT site FROM registration WHERE member_id=? AND enabled=1 ORDER BY site", (closed_id,),
    ):
        if _registration(tx, registration["site"], kept_id) is None:
            tx.execute(
                "INSERT INTO registration(member_id, site) VALUES (?, ?)",
                (kept_id, registration["site"]),
            )
            transferred.append(registration["site"])
    tx.execute(
        "UPDATE registration SET enabled=0, revision=revision+1 WHERE member_id=? AND enabled=1",
        (closed_id,),
    )

    # 原卡的口令作废，日后只能凭保留的主身份办理。保留卡本身处于保护状态时
    # 不能借归并绕开，既不改写它，也不重置它的口令。
    tx.execute(
        "UPDATE member SET pin=NULL, epoch=0, held=0, merged_into=? WHERE member_id=?",
        (kept_id, closed_id),
    )
    if closed["held"] and kept["epoch"] > 0 and not kept["held"]:
        # 原卡上的遗失或冒用尚未结案：保护随身份保留，不能因归并解除。
        tx.execute("UPDATE member SET held=1, epoch=epoch+1 WHERE member_id=?", (kept_id,))
        ended_held = sessions.close_seats(tx, "credential_held", member_id=kept_id)
        cancelled_held = desk.cancel_scope(
            tx, "credential_held", actor=actor.username, member_id=kept_id,
        )
    else:
        ended_held = cancelled_held = 0

    kept_after = _member(tx, kept_id)
    credential = "held" if kept_after["held"] else "retained" if kept_after["epoch"] > 0 else "unclaimed"
    result = {
        "merge_id": merge_id,
        "state": "confirmed",
        "kept_member_id": kept_id,
        "kept_badge": kept_after["badge"],
        "closed_member_id": closed_id,
        "closed_badge": closed["badge"],
        "kept_sites": [item["site"] for item in _sites(tx, kept_id)],
        "closed_sites": [item["site"] for item in _sites(tx, closed_id)],
        "transferred_sites": transferred,
        "credential": credential,
        "credential_held": bool(kept_after["held"]),
        "ended_seats": ended_closed + ended_held,
        "cancelled_permits": cancelled_closed + cancelled_held,
        "restrictions": restrictions,
        "confirmed_at": tx.now,
    }
    tx.execute(
        "UPDATE merge_request SET state='confirmed', confirmed_by=?, confirmed_at=?, "
        "result=?, updated_at=? WHERE merge_id=?",
        (actor.username, tx.now, json.dumps(result, sort_keys=True), tx.now, merge_id),
    )
    detail = {
        "merge_id": merge_id,
        "kept_member_id": kept_id,
        "kept_badge": result["kept_badge"],
        "closed_member_id": closed_id,
        "closed_badge": result["closed_badge"],
        "kept_sites": result["kept_sites"],
        "closed_sites": result["closed_sites"],
        "credential": credential,
        "restrictions": result["restrictions"],
    }
    for event_site in sorted({row["site"], row["counterpart_site"]}):
        audit.record(
            tx, "merge_confirmed", actor=actor.username, subject=kept_id, site=event_site, detail=detail,
        )
    audit.record(
        tx, "member_merged", actor=actor.username, subject=closed_id,
        site=row["site"] if closed_id == row["member_id"] else row["counterpart_site"], detail=detail,
    )
    return result


def listing(
    tx: Transaction,
    actor: StaffActor,
    *,
    site: str,
    after: str,
    limit: int,
    state: str | None,
) -> dict:
    actor.role(tx, site, "reviewer")
    query = "SELECT * FROM merge_request WHERE (site=? OR counterpart_site=?) AND merge_id>?"
    parameters: list = [site, site, after]
    if state is not None:
        condition = {
            "proposed": " AND state='proposed' AND expires_at>?",
            "confirmed": " AND state='confirmed'",
            "expired": " AND (state='expired' OR (state='proposed' AND expires_at<=?))",
        }[state]
        query += condition
        if condition.count("?") == 1:
            parameters.append(tx.now)
    parameters.append(limit + 1)
    rows = tx.rows(query + " ORDER BY merge_id LIMIT ?", tuple(parameters))
    items = []
    for row in rows[:limit]:
        if _expire(tx, row):
            row = _fetch(tx, row["merge_id"])
        items.append(_parse(row))
    return {"merges": items, "next_after": items[-1]["merge_id"] if len(rows) > limit else None}


def show(tx: Transaction, actor: StaffActor, *, site: str, merge_id: str) -> dict:
    actor.role(tx, site, "reviewer")
    row = tx.one(
        "SELECT * FROM merge_request WHERE merge_id=? AND (site=? OR counterpart_site=?)",
        (merge_id, site, site),
    )
    if row is None:
        raise missing("归并申请")
    _expire(tx, row)
    row = _fetch(tx, merge_id)
    return {**_parse(row), "members": _cards(tx, row["member_id"], row["counterpart_id"])}
