"""Хранилище памяти: операции над фактами, чистка и запреты."""
import pytest

from tests.services.memory.conftest import DAY, NOW, add, msg


async def all_facts(store, statuses=("active", "disputed", "forgotten")):
    return await store.facts([s.id for s in await store.subjects()], statuses)


async def test_edit_updates_text_and_keeps_processed(store):
    await store.save_message(msg(1, "первый"))
    await store.save_message(msg(1, "исправлен"))
    assert [m.text for m in await store.pending()] == ["исправлен"]
    await store.apply([], [1], NOW)
    await store.save_message(msg(1, "ещё раз"))
    assert await store.pending() == []


async def test_pending_is_ordered_by_time(store):
    await store.save_message(msg(2, ts=NOW + 5))
    await store.save_message(msg(3, ts=NOW))
    assert [m.message_id for m in await store.pending()] == [3, 2]


async def test_apply_is_atomic(store):
    await store.save_message(msg(1))
    with pytest.raises(KeyError):
        await store.apply([add("любит чай"), {"op": "add"}], [1], NOW)
    assert await all_facts(store) == []
    assert len(await store.pending()) == 1


async def test_confirm_bumps_hits_and_last_seen(store):
    await store.apply([add("любит чай")], [], NOW)
    fact = (await all_facts(store))[0]
    await store.apply([{"op": "confirm", "fact_id": fact.id}], [], NOW + DAY)
    fact = (await all_facts(store))[0]
    assert (fact.hits, fact.first_seen, fact.last_seen) == (2, NOW, NOW + DAY)


async def test_same_text_is_confirmed_not_duplicated(store):
    await store.apply([add("Любит чай"), add("любит ЧАЙ.")], [], NOW)
    facts = await all_facts(store)
    assert len(facts) == 1 and facts[0].hits == 2


async def test_update_remove_dispute(store):
    await store.apply([add("а"), add("б"), add("в")], [], NOW)
    a, b, c = await all_facts(store)
    await store.apply([
        {"op": "update", "fact_id": a.id, "text": "А2"},
        {"op": "remove", "fact_id": b.id},
        {"op": "dispute", "fact_id": c.id},
    ], [], NOW + 1)
    assert [(f.text, f.status) for f in await all_facts(store)] == [("А2", "active"), ("в", "disputed")]
    await store.apply([{"op": "confirm", "fact_id": c.id}], [], NOW + 2)
    assert (await all_facts(store))[1].status == "active"


async def test_subject_found_by_alias(store):
    teacher = {"kind": "teacher", "name": "Пётр Сидоров"}
    await store.apply([
        {"op": "add", "subject": teacher, "kind": "attitude", "text": "строгий"},
        {"op": "alias", "subject": teacher, "alias": "Сидорыч"},
        {"op": "add", "subject": {"kind": "teacher", "name": "сидорыч"}, "kind": "joke", "text": "зачёт-лотерея"},
    ], [], NOW)
    subjects = await store.subjects()
    assert len(subjects) == 1 and subjects[0].aliases == ["Сидорыч"]
    assert len(await all_facts(store)) == 2


async def test_short_and_full_name_are_one_person(store):
    def about(name, kind="teacher"):
        return {"op": "add", "subject": {"kind": kind, "name": name}, "kind": "fact", "text": name}
    await store.apply([about("Сидоров"), about("Сидоров Пётр Ильич", "person"), about("Сидоров")], [], NOW)
    subjects = await store.subjects()
    assert [(s.name, s.aliases) for s in subjects] == [("Сидоров Пётр Ильич", ["Сидоров"])]


async def test_ambiguous_surname_is_not_merged(store):
    def about(name):
        return {"op": "add", "subject": {"kind": "teacher", "name": name}, "kind": "fact", "text": name}
    await store.apply([about("Сидоров Пётр"), about("Сидоров Олег"), about("Сидоров")], [], NOW)
    assert len(await store.subjects()) == 3


async def test_cleanup_ages(store):
    await store.save_message(msg(1, ts=NOW - 8 * DAY))
    await store.save_message(msg(2, ts=NOW - 6 * DAY))
    old = NOW - 401 * DAY
    await store.apply([add("разовое"), add("частое")], [], old)
    await store.apply([add("частое")], [], old)
    await store.set_own_fact(1, "Анна Иванова", "add", "о себе", None, old)
    await store.cleanup(NOW)
    assert [m.message_id for m in await store.pending()] == [2]
    assert {f.text for f in await all_facts(store)} == {"частое", "о себе"}


async def test_cap_25_drops_least_confirmed(store):
    await store.apply([add("важное")], [], NOW - DAY)
    await store.apply([add("важное")], [], NOW - DAY)
    await store.apply([add(f"факт {i}") for i in range(25)], [], NOW)
    texts = {f.text for f in await all_facts(store)}
    assert len(texts) == 25 and "важное" in texts


async def test_own_fact_of_other_user_untouched(store):
    await store.apply([add("любит чай", user_id=1)], [], NOW)
    fact = (await all_facts(store))[0]
    assert not await store.set_own_fact(2, "Пётр", "forget", None, fact.id, NOW)
    assert not await store.set_own_fact(2, "Пётр", "update", "враньё", fact.id, NOW)
    assert (await all_facts(store))[0].text == "любит чай"


async def test_forgotten_stays_forgotten(store):
    await store.apply([add("любит чай")], [], NOW)
    fact = (await all_facts(store))[0]
    assert await store.set_own_fact(1, "Анна", "forget", None, fact.id, NOW)
    await store.apply([add("Любит чай"), {"op": "confirm", "fact_id": fact.id}], [], NOW)
    await store.cleanup(NOW + 500 * DAY)
    assert [f.status for f in await all_facts(store)] == ["forgotten"]


async def test_self_fact_not_changed_by_apply(store):
    await store.set_own_fact(1, "Анна", "add", "родом с севера", None, NOW)
    fact = (await all_facts(store))[0]
    await store.apply([{"op": "update", "fact_id": fact.id, "text": "с юга"},
                       {"op": "dispute", "fact_id": fact.id}, {"op": "remove", "fact_id": fact.id}], [], NOW)
    fact = (await all_facts(store))[0]
    assert (fact.text, fact.status, fact.source) == ("родом с севера", "active", "self")


async def test_forget_people_removes_facts_and_messages(store):
    await store.save_message(msg(1, user_id=1))
    await store.save_message(msg(2, user_id=2))
    await store.apply([add("а", user_id=1), add("б", user_id=2)], [], NOW)
    await store.forget_people({1})
    assert [m.user_id for m in await store.pending()] == [2]
    assert [f.text for f in await all_facts(store)] == ["б"]


async def test_search_announcements_case_insensitive_cyrillic(store):
    await store.save_announcement(msg(1, "ОПЛАТА за семестр до 15 числа", ts=NOW - DAY))
    await store.save_announcement(msg(2, "Сбор у входа"))
    await store.save_announcement(msg(3, "оплатить можно онлайн"))
    found = await store.search_announcements(["оплат"])
    assert [m.message_id for m in found] == [3, 1]
