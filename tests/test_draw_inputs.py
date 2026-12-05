import uuid

import pytest

from app.services.draw_service import check_pairs, hash_draw_inputs, impossibility_reason

A, B, C, D = sorted(uuid.uuid4() for _ in range(4))


def test_hash_does_not_depend_on_order():
    assert hash_draw_inputs([A, B, C], [(A, B), (B, C)]) == hash_draw_inputs([C, A, B], [(B, C), (A, B)])


@pytest.mark.parametrize(
    "members, exclusions",
    [([A, B, C, D], [(A, B)]), ([A, B], [(A, B)]), ([A, B, C], []), ([A, B, C], [(A, C)])],
)
def test_hash_changes_with_inputs(members, exclusions):
    assert len(hash_draw_inputs(members, exclusions)) == 64
    assert hash_draw_inputs(members, exclusions) != hash_draw_inputs([A, B, C], [(A, B)])


def names(*ids):
    return {member_id: (uuid.uuid4(), f"Участник {index}") for index, member_id in enumerate(ids)}


@pytest.mark.parametrize(
    "members, exclusions, expected",
    [
        (names(A), [], "Для жеребьёвки нужно минимум 2 участника."),
        (names(A, B), [(A, B)], "У участника «Участник 0» исключены все возможные получатели."),
        (names(A, B, C), [(A, B), (B, C)], "У участника «Участник 1» исключены все возможные получатели."),
        (names(A, B, C, D), [(A, B), (A, C), (B, C)], None),
        (names(A, B, C), [(A, B)], None),
    ],
)
def test_impossibility_reason(members, exclusions, expected):
    assert impossibility_reason(members, exclusions) == expected


# Каждый пример нарушает ровно один инвариант при участниках A–D и исключении (A, B)
@pytest.mark.parametrize(
    "pairs",
    [
        {A: C, C: A, B: D, uuid.UUID(int=1): B},
        {A: C, C: A, B: C, D: A},
        {A: C, C: D, D: A, B: B},
        {A: B, B: C, C: D, D: A},
        {B: A, A: C, C: D, D: B},
    ],
    ids=["wrong givers", "wrong receivers", "self assignment", "excluded pair", "excluded pair reversed"],
)
def test_invalid_result_is_rejected(pairs):
    with pytest.raises(RuntimeError):
        check_pairs(pairs, [A, B, C, D], [(A, B)])


def test_valid_result_is_accepted():
    check_pairs({A: C, C: B, B: D, D: A}, [A, B, C, D], [(A, B)])
