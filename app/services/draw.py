import random
from collections import deque
from collections.abc import Hashable, Iterable


class DrawImpossibleError(Exception):
    pass


def draw_pairs(
    participant_ids: Iterable[Hashable],
    exclusions: Iterable[tuple[Hashable, Hashable]],
    rng: random.Random | None = None,
) -> dict[Hashable, Hashable]:
    participants = list(participant_ids)
    forbidden = forbidden_receivers(participants, exclusions)
    if rng is None:
        # Системный источник: результат нельзя восстановить по состоянию генератора
        rng = random.SystemRandom()

    candidates = {}
    for giver in participants:
        allowed = [receiver for receiver in participants if receiver not in forbidden[giver]]
        rng.shuffle(allowed)
        candidates[giver] = allowed

    givers = participants.copy()
    rng.shuffle(givers)
    receiver_of = {}
    giver_of = {}
    for giver in givers:
        # Без пути у достигнутых поиском дарителей (этого и обработанных ранее) соседей на одного
        # меньше, чем их самих. Остальные дарители это не изменят: полного распределения нет.
        if not assign(giver, candidates, receiver_of, giver_of):
            raise DrawImpossibleError("Невозможно распределить пары с учетом исключений")
    return {giver: receiver_of[giver] for giver in participants}


def forbidden_receivers(participants: list, exclusions: Iterable) -> dict[Hashable, set]:
    if len(participants) < 2:
        raise ValueError("Для жеребьевки нужно минимум два участника")
    if len(set(participants)) != len(participants):
        raise ValueError("Участники повторяются")

    forbidden = {person: {person} for person in participants}
    for pair in exclusions:
        if not isinstance(pair, (tuple, list)) or len(pair) != 2:
            raise ValueError("Исключение должно быть парой участников")
        first, second = pair
        if first not in forbidden or second not in forbidden:
            raise ValueError("Исключение ссылается на неизвестного участника")
        if first is second or first == second:
            raise ValueError("Исключение должно связывать двух разных участников")
        forbidden[first].add(second)
        forbidden[second].add(first)
    return forbidden


def assign(giver: Hashable, candidates: dict, receiver_of: dict, giver_of: dict) -> bool:
    # Увеличивающий путь ищется обходом в ширину, а не рекурсией: путь бывает длиной
    # почти в число участников, и на больших группах рекурсия уперлась бы в лимит Python.
    reached_from = {}
    queue = deque([giver])
    while queue:
        current = queue.popleft()
        for receiver in candidates[current]:
            if receiver in reached_from:
                continue
            reached_from[receiver] = current
            if receiver in giver_of:
                queue.append(giver_of[receiver])
                continue
            # Получатель свободен: идем по пути назад; каждый даритель берет найденного
            # получателя, а прежнего уступает дарителю, который дошел до него.
            while True:
                path_giver = reached_from[receiver]
                previous_receiver = receiver_of.get(path_giver)
                receiver_of[path_giver] = receiver
                giver_of[receiver] = path_giver
                # Не ==: хешируемый ID может быть не равен сам себе, как float("nan")
                if path_giver is giver:
                    return True
                receiver = previous_receiver
    return False
