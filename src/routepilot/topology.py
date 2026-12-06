"""Bounded boarding walks over provider supplied, dated railway topology."""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class NetworkTopology:
    cities: tuple[str, ...]
    edges: tuple[tuple[str, str], ...]
    start_date: date
    end_date: date
    complete: bool
    version: str

    def __post_init__(self) -> None:
        if (not self.version or self.start_date > self.end_date
                or len(set(self.cities)) != len(self.cities)
                or any(not c.strip() for c in self.cities)
                or len(set(self.edges)) != len(self.edges)
                or any(a not in self.cities or b not in self.cities for a, b in self.edges)):
            raise ValueError("拓扑城市、边、版本或日期范围无效")

    def candidate_intervals(self, origin: str, destination: str,
                            max_transfers: int) -> tuple[tuple[str, str], ...]:
        """Union of edges on ALL walks of <= K boardings, including city revisits.

        An edge denotes a purchasable through interval, not adjacent track or
        stop pairs. Keeping repeated cities avoids pruning useful station changes.
        Dynamic reachability avoids exponential enumeration of city paths.
        """
        if not 0 <= max_transfers <= 6:
            raise ValueError("候选中转上限必须为0～6")
        boardings = max_transfers + 1
        forward = [{origin}]
        backward = [{destination}]
        for _ in range(boardings):
            forward.append(forward[-1] | {b for a, b in self.edges if a in forward[-1]})
            backward.append(backward[-1] | {a for a, b in self.edges if b in backward[-1]})
        return tuple(sorted({(a, b) for a, b in self.edges
                             if any(a in forward[i] and b in backward[boardings-i-1]
                                    for i in range(boardings))}))
