"""Exact branch-and-bound solver for Cyberpunk 2077 Breach Protocol."""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Sequence, Tuple


@dataclass
class BreachSolution:
    path: List[Tuple[int, int]]  # list of (row, col)
    tokens: List[str]
    solved_indices: List[int]  # 0-based indices into daemons
    total_daemons: int
    all_possible: bool


def _contains_subsequence(seq: Sequence[str], target: Sequence[str]) -> bool:
    tlen = len(target)
    if tlen == 0:
        return True
    if tlen > len(seq):
        return False
    for i in range(len(seq) - tlen + 1):
        if list(seq[i : i + tlen]) == list(target):
            return True
    return False


def _min_remaining_needed(seq: Sequence[str], target: Sequence[str]) -> int:
    """Minimum extra tokens needed to complete `target` at the end of `seq`."""
    if _contains_subsequence(seq, target):
        return 0
    max_overlap = min(len(seq), len(target) - 1)
    for k in range(max_overlap, 0, -1):
        if list(seq[-k:]) == list(target[:k]):
            return len(target) - k
    return len(target)


def solve_breach(
    matrix: List[List[str]],
    daemons: List[List[str]],
    buffer_size: int,
) -> BreachSolution:
    nrows = len(matrix)
    ncols = len(matrix[0]) if nrows else 0
    num_daemons = len(daemons)

    # Strictly prioritize highest-tier daemons (Expert > Advanced > Basic):
    # powers-of-2 weights ensure Expert (4) always beats Basic+Advanced (3),
    # while still preferring Expert+Advanced (6) or All 3 (7) whenever possible.
    weights = [1 << i for i in range(num_daemons)]

    best_score = (-1, -999)  # (priority_weight, -path_len)
    best_path: List[Tuple[int, int]] = []
    best_solved: List[int] = []

    visited = [[False] * ncols for _ in range(nrows)]
    cur_path: List[Tuple[int, int]] = []
    cur_tokens: List[str] = []

    def dfs(step: int, index: int, is_row: bool) -> None:
        nonlocal best_score, best_path, best_solved

        # Evaluate current prefix
        solved_now = [
            i for i, d in enumerate(daemons) if _contains_subsequence(cur_tokens, d)
        ]
        if solved_now:
            wgt = sum(weights[i] for i in solved_now)
            score = (wgt, -len(cur_path))
            if score > best_score:
                best_score = score
                best_path = list(cur_path)
                best_solved = solved_now

        rem = buffer_size - step
        if rem <= 0:
            return

        # Branch-and-bound upper bound check
        max_wgt = 0
        for i, d in enumerate(daemons):
            if _min_remaining_needed(cur_tokens, d) <= rem:
                max_wgt += weights[i]

        if max_wgt < best_score[0]:
            return
        if max_wgt == best_score[0] and -(step + 1) <= best_score[1]:
            return

        if is_row:
            r = index
            for c in range(ncols):
                if not visited[r][c]:
                    visited[r][c] = True
                    cur_path.append((r, c))
                    cur_tokens.append(matrix[r][c])
                    dfs(step + 1, c, False)
                    cur_tokens.pop()
                    cur_path.pop()
                    visited[r][c] = False
        else:
            c = index
            for r in range(nrows):
                if not visited[r][c]:
                    visited[r][c] = True
                    cur_path.append((r, c))
                    cur_tokens.append(matrix[r][c])
                    dfs(step + 1, r, True)
                    cur_tokens.pop()
                    cur_path.pop()
                    visited[r][c] = False

    dfs(0, 0, True)

    return BreachSolution(
        path=best_path,
        tokens=[matrix[r][c] for r, c in best_path],
        solved_indices=best_solved,
        total_daemons=num_daemons,
        all_possible=(len(best_solved) == num_daemons),
    )
