import copy
import itertools
import random
import uuid

import pytest

from app.services.draw import DrawImpossibleError, assign, draw_pairs


def is_forbidden(giver, receiver, exclusions) -> bool:
    return giver == receiver or (giver, receiver) in exclusions or (receiver, giver) in exclusions


def check_pairs(pairs: dict, participants: list, exclusions: list):
    exclusions = set(exclusions)
    assert len(pairs) == len(participants)
    assert set(pairs) == set(participants)
    assert set(pairs.values()) == set(participants)
    for giver, receiver in pairs.items():
        assert not is_forbidden(giver, receiver, exclusions)


def all_solutions(participants: list, exclusions: list) -> list[dict]:
    exclusions = set(exclusions)
    solutions = []
    for receivers in itertools.permutations(participants):
        pairs = dict(zip(participants, receivers))
        if not any(is_forbidden(giver, receiver, exclusions) for giver, receiver in pairs.items()):
            solutions.append(pairs)
    return solutions


def path_exclusions(participants: list) -> list:
    neighbours = set(itertools.pairwise(participants))
    return [pair for pair in itertools.combinations(participants, 2) if pair not in neighbours]


def random_exclusions(participants: list, share: float, rng: random.Random) -> list:
    return [pair for pair in itertools.combinations(participants, 2) if rng.random() < share]


def test_two_participants_give_to_each_other():
    assert draw_pairs([1, 2], []) == {1: 2, 2: 1}


def test_three_participants_form_a_cycle():
    pairs = draw_pairs(["a", "b", "c"], [], random.Random(1))
    check_pairs(pairs, ["a", "b", "c"], [])
    assert pairs in ({"a": "b", "b": "c", "c": "a"}, {"a": "c", "c": "b", "b": "a"})


@pytest.mark.parametrize("seed", range(20))
def test_six_participants_without_exclusions(seed):
    participants = list(range(6))
    check_pairs(draw_pairs(participants, [], random.Random(seed)), participants, [])


def test_uuid_ids_are_returned_unchanged():
    participants = [uuid.uuid4() for _ in range(5)]
    pairs = draw_pairs(participants, [(participants[0], participants[1])])

    check_pairs(pairs, participants, [(participants[0], participants[1])])
    original_objects = {id(person) for person in participants}
    assert {id(giver) for giver in pairs} == original_objects
    assert {id(receiver) for receiver in pairs.values()} == original_objects


def test_id_not_equal_to_itself_is_assigned():
    nan = float("nan")
    pairs = draw_pairs([nan, 1], [], random.Random(1))

    assert len(pairs) == 2
    assert pairs[nan] == 1
    assert pairs[1] is nan


def test_self_exclusion_of_id_not_equal_to_itself_is_invalid():
    nan = float("nan")
    with pytest.raises(ValueError):
        draw_pairs([nan, 1, 2], [(nan, nan)])


@pytest.mark.parametrize("exclusions", [[(1, 2)], [(1, 2), (3, 4), (1, 5)], [(1, 2), (2, 1), (1, 2)]])
def test_exclusions_are_respected(exclusions):
    participants = [1, 2, 3, 4, 5]
    for seed in range(50):
        check_pairs(draw_pairs(participants, exclusions, random.Random(seed)), participants, exclusions)


def test_exclusion_works_in_both_directions():
    participants = [1, 2, 3, 4]
    for seed in range(100):
        pairs = draw_pairs(participants, [(2, 1)], random.Random(seed))
        assert pairs[1] != 2
        assert pairs[2] != 1


def test_symmetric_exclusion_makes_three_participants_impossible():
    # Если бы запрещалось только 1 -> 2, подошло бы 1 -> 3 -> 2 -> 1
    with pytest.raises(DrawImpossibleError):
        draw_pairs([1, 2, 3], [(1, 2)])


def test_excluded_pair_of_two_is_impossible():
    with pytest.raises(DrawImpossibleError):
        draw_pairs(["a", "b"], [("a", "b")])


def test_impossible_although_everyone_has_a_candidate():
    participants = [1, 2, 3, 4]
    exclusions = [(1, 2), (1, 3), (2, 3)]
    for giver in participants:
        assert any(not is_forbidden(giver, receiver, exclusions) for receiver in participants)
    assert all_solutions(participants, exclusions) == []

    for seed in range(20):
        with pytest.raises(DrawImpossibleError):
            draw_pairs(participants, exclusions, random.Random(seed))


def test_assign_moves_earlier_giver_along_augmenting_path():
    candidates = {"anna": ["oleg", "ivan"], "boris": ["oleg"]}
    receiver_of = {}
    giver_of = {}

    assert assign("anna", candidates, receiver_of, giver_of)
    assert receiver_of == {"anna": "oleg"}
    assert assign("boris", candidates, receiver_of, giver_of)
    assert receiver_of == {"anna": "ivan", "boris": "oleg"}
    assert giver_of == {"ivan": "anna", "oleg": "boris"}


def test_unique_solution_requires_reassignment():
    participants = list(range(8))
    exclusions = path_exclusions(participants)
    expected = {0: 1, 1: 0, 2: 3, 3: 2, 4: 5, 5: 4, 6: 7, 7: 6}
    assert all_solutions(participants, exclusions) == [expected]

    for seed in range(200):
        assert draw_pairs(participants, exclusions, random.Random(seed)) == expected


def test_matches_brute_force_on_random_graphs():
    generator = random.Random(2026)
    outcomes = {"possible": 0, "impossible": 0}
    for _ in range(600):
        participants = list(range(generator.randint(2, 7)))
        exclusions = random_exclusions(participants, generator.choice([0.2, 0.4, 0.6, 0.8]), generator)
        has_solution = bool(all_solutions(participants, exclusions))
        rng = random.Random(generator.random())
        if has_solution:
            check_pairs(draw_pairs(participants, exclusions, rng), participants, exclusions)
            outcomes["possible"] += 1
        else:
            with pytest.raises(DrawImpossibleError):
                draw_pairs(participants, exclusions, rng)
            outcomes["impossible"] += 1
    assert min(outcomes.values()) > 100


@pytest.mark.parametrize("size", [250, 500])
def test_large_groups(size):
    generator = random.Random(size)
    participants = [uuid.UUID(int=generator.getrandbits(128)) for _ in range(size)]
    exclusions = random_exclusions(participants, 0.3, generator)
    check_pairs(draw_pairs(participants, exclusions, random.Random(1)), participants, exclusions)

    long_path = path_exclusions(participants)
    check_pairs(draw_pairs(participants, long_path, random.Random(1)), participants, long_path)

    # Половина участников исключена друг для друга, а получателей вне ее меньше, чем дарителей
    closed_group = participants[: size // 2 + 1]
    with pytest.raises(DrawImpossibleError):
        draw_pairs(participants, list(itertools.combinations(closed_group, 2)), random.Random(1))


def test_same_seed_gives_same_result():
    participants = [f"user-{number}" for number in range(12)]
    exclusions = [("user-0", "user-1"), ("user-2", "user-5")]
    first = draw_pairs(participants, exclusions, random.Random(42))
    assert draw_pairs(participants, exclusions, random.Random(42)) == first


def test_different_seeds_give_different_valid_results():
    participants = list(range(6))
    results = set()
    for seed in range(50):
        pairs = draw_pairs(participants, [(0, 1)], random.Random(seed))
        check_pairs(pairs, participants, [(0, 1)])
        results.add(tuple(sorted(pairs.items())))
    assert len(results) > 10


def test_shuffles_givers_and_each_candidate_list():
    shuffled = []

    class RecordingRandom(random.Random):
        def shuffle(self, items):
            shuffled.append(sorted(items))
            super().shuffle(items)

    draw_pairs([1, 2, 3, 4], [(1, 2)], RecordingRandom(0))
    assert sorted(shuffled) == [[1, 2, 3], [1, 2, 3, 4], [1, 2, 4], [3, 4], [3, 4]]


def test_mutual_pairs_are_allowed():
    participants = [1, 2, 3, 4]
    results = [draw_pairs(participants, [], random.Random(seed)) for seed in range(100)]
    assert any(pairs[pairs[1]] == 1 for pairs in results)
    assert any(pairs[pairs[1]] != 1 for pairs in results)


def test_global_random_state_is_untouched():
    state = random.getstate()
    draw_pairs(list(range(10)), [(0, 1)])
    draw_pairs(list(range(10)), [(0, 1)], random.Random(3))
    assert random.getstate() == state


def test_inputs_are_not_modified():
    participants = [3, 1, 4, 5, 9]
    exclusions = [[3, 1], (4, 5)]
    participants_before = copy.deepcopy(participants)
    exclusions_before = copy.deepcopy(exclusions)

    draw_pairs(participants, exclusions, random.Random(0))

    assert participants == participants_before
    assert exclusions == exclusions_before


def test_accepts_one_pass_iterables():
    pairs = draw_pairs(iter([1, 2, 3]), iter([]), random.Random(0))
    check_pairs(pairs, [1, 2, 3], [])


@pytest.mark.parametrize(
    ("participants", "exclusions"),
    [
        ([], []),
        ([1], []),
        ([1, 2, 1], []),
        ([1, 2, 3], [(1, 4)]),
        ([1, 2, 3], [(4, 1)]),
        ([1, 2, 3], [(1, 1)]),
        ([1, 2, 3], [(1,)]),
        ([1, 2, 3], [(1, 2, 3)]),
        ([1, 2, 3], [1]),
        ([1, 2, 3], [{1, 2}]),
        (["a", "b", "c"], ["ab"]),
        ([1, 2, 3], [None]),
    ],
)
def test_invalid_input(participants, exclusions):
    with pytest.raises(ValueError):
        draw_pairs(participants, exclusions)
