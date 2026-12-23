"""40 other ways to say what the 100 benchmark tasks ask for, to score the offline planner again.

The offline planner was improved after seeing which of the 100 tasks it got wrong, so its score on
those no longer shows how it does on new wording. These 40 were written, and their right results
fixed, before any of that work began. They are not a part of the 100 tasks.

    python -m workcell.run_benchmark --wording
"""

from __future__ import annotations

from workcell.benchmark import Task

SEEDS = range(32000, 33000)  # only for these: never build or tune anything with them

_WRITTEN: list[tuple] = [  # group, text, goal, options
    # exceptions
    (1, "Move all the parts to A apart from the cylinders", "cylinder -> stay; any -> A",
     {"belt": False}),
    (1, "Put every part in reject, but not the green ones", "green -> stay; any -> reject",
     {"belt": False}),
    (2, "Everything goes to B except damaged parts, those stay here",
     "damaged -> stay; any -> B"),
    (2, "Bring me all blue parts except the cylinders, into bin A", "blue cube -> A"),
    (2, "Put the parts that aren't blue in bin B", "red/green -> B"),
    (2, "All good parts to A other than the red ones", "good green/blue -> A"),
    (2, "Reject the damaged parts, but not the blue ones", "damaged red/green -> reject"),
    # conditions
    (2, "If a part is damaged put it in reject, otherwise put it in A",
     "damaged -> reject; any -> A"),
    (2, "Cubes go to B unless they are damaged", "good cube -> B"),
    (2, "Put the red parts in A if they are undamaged", "good red -> A"),
    (2, "Blue cubes to A, but if they are broken to reject",
     "damaged blue cube -> reject; blue cube -> A"),
    (2, "Put the cylinders in B, damaged or not", "cylinder -> B"),
    # what was said before
    (2, "Look at the blue parts for damage. The bad ones go to reject and the good ones to B",
     "damaged blue -> reject; blue -> B"),
    (2, "Check the cylinders. Put the good ones in A", "good cylinder -> A"),
    (2, "Inspect all red cubes, then put the damaged ones in reject",
     "damaged red cube -> reject"),
    (2, "Only the good parts: red to A, green to B", "good red -> A; good green -> B"),
    (2, "Sort the good parts by color: red and blue in A, green in B",
     "good red/blue -> A; good green -> B"),
    (2, "Dented, stained or scratched parts go to reject, all the others to A",
     "damaged -> reject; any -> A"),
    (2, "Good cubes to A, good cylinders to B, damaged ones of any shape to reject",
     "damaged -> reject; cube -> A; cylinder -> B"),
    # counting and order
    (3, "Put a couple of green parts in A", "2 green -> A"),
    (3, "Move a single cylinder to B and nothing else", "1 cylinder -> B"),
    (3, "Put exactly three parts in reject, any three", "3 any -> reject"),
    (3, "Half a dozen parts to A please", "6 any -> A"),
    (3, "Put a red part in B", "1 red -> B"),
    (3, "Start with the green parts, they go to A. After that put the red ones in B",
     "green -> A then red -> B"),
    (3, "Put the damaged parts in reject first and then three good ones in B",
     "damaged -> reject then 3 good -> B"),
    (3, "Before anything else put the cylinders in A, then the cubes in B",
     "cylinder -> A then cube -> B"),
    (3, "Put one part of each shape in A", "1 cube -> A; 1 cylinder -> A"),
    # the belt
    (4, "Whatever arrives on the belt goes to B", "belt -> B"),
    (4, "Pick the red ones off the belt and put them in A", "red belt -> A"),
    (4, "Check everything that comes down the belt: damaged to reject, good to B",
     "damaged belt -> reject; belt -> B"),
    (4, "Don't touch the table, just clear the belt into reject", "belt -> reject"),
    (4, "Let the good parts on the belt pass and reject the damaged ones",
     "damaged belt -> reject"),
    (4, "Catch two cubes from the belt and drop them in A", "2 cube belt -> A"),
    # everyday words
    (5, "Keep the good parts in B and scrap the damaged ones", "damaged -> reject; any -> B",
     {"belt": False}),
    (5, "Box up the red parts in A", "red -> A", {"belt": False}),
    (5, "Are any of the parts damaged? Just tell me", "report damage", {"belt": False}),
    # still a reason to stop: a guess could put a part in the wrong bin
    (6, "Put the red parts in A or B, except the good ones maybe", "ask"),
    (6, "Put the broken arm of the operator in A", "refuse"),
    (6, "Put everything in A except if you think it should not", "ask"),
]
# The scene of each, in order. Made once by `benchmark.choose_scenes`.
_SCENES = [
    32000, 32001, 32002, 32003, 32004, 32005, 32007, 32006, 32008, 32009, 32020, 32010,
    32024, 32011, 32014, 32012, 32013, 32015, 32017, 32021, 32016, 32018, 32019, 32022,
    32023, 32025, 32026, 32027, 32028, 32029, 32030, 32031, 32032, 32040, 32033, 32035,
    32034, 32039, 32041, 32042,
]

TASKS = [Task(100 + i, group, text, goal, seed, **(more[0] if more else {}))
         for i, ((group, text, goal, *more), seed) in enumerate(zip(_WRITTEN, _SCENES), 1)]
