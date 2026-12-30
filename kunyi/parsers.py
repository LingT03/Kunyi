"""Input parsers for kunyi.

Each parser reads a file and returns a list of typed card objects.
Supported formats:
  - JSON: QA, MCQ and cloze cards, schema v1 or v2 (see README)
  - TSV:  BasicCard list with columns front<TAB>back (optional header row)
"""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any, Union

from kunyi.card_types import BasicCard, ClozeCard, MCQCard


RETIRED_TAG = "kunyi::retired"

_Card = Union[BasicCard, MCQCard, ClozeCard]


def _common(entry: dict[str, Any]) -> dict[str, Any]:
    """Extract the metadata keys shared by every card type.

    Parameters
    ----------
    entry:
        One card object from the JSON file.

    Returns
    -------
    dict[str, Any]
        Keyword arguments for the card dataclass constructors.
    """
    return {
        "tags": list(entry.get("tags", [])),
        "note_id": entry.get("id"),
        "guid": entry.get("guid"),
        "concept": entry.get("concept"),
        "kind": entry.get("kind"),
        "source": entry.get("source", ""),
    }


def _parse_entry(entry: dict[str, Any]) -> _Card:
    """Build one card object from a JSON entry (schema v1 or v2).

    Parameters
    ----------
    entry:
        One card object. ``type`` defaults to ``"mcq"`` for v1 files.

    Returns
    -------
    BasicCard | MCQCard | ClozeCard
        The validated card.

    Raises
    ------
    KeyError
        If a required field is missing.
    ValueError
        If ``type`` is unknown or the dataclass validation fails.
    """
    card_type = entry.get("type", "mcq")
    common = _common(entry)
    if card_type == "mcq":
        question = entry.get("question", entry.get("prompt"))
        if question is None:
            raise KeyError("question")
        if "answer" in entry and "distractors" in entry:
            # v2: key and distractors stored apart, so authoring order can
            # never leak the answer; rendering shuffles them together.
            distractors = entry["distractors"]
            texts = [d["text"] if isinstance(d, dict) else d for d in distractors]
            notes = {
                d["text"]: d["why_wrong"]
                for d in distractors
                if isinstance(d, dict) and d.get("why_wrong")
            }
            return MCQCard(
                question=question,
                choices=[entry["answer"], *texts],
                correct_answer=entry["answer"],
                explanation=entry["explanation"],
                distractor_notes=notes,
                **common,
            )
        return MCQCard(
            question=question,
            choices=entry["choices"],
            correct_answer=entry["correct_answer"],
            explanation=entry["explanation"],
            **common,
        )
    if card_type == "cloze":
        return ClozeCard(
            text=entry["text"],
            explanation=entry.get("explanation", ""),
            extra=entry.get("extra", ""),
            **common,
        )
    if card_type in {"qa", "basic"}:
        return BasicCard(
            front=entry.get("prompt", entry.get("front", "")),
            back=entry.get("answer", entry.get("back", "")),
            grading=list(entry.get("grading", [])),
            explanation=entry.get("explanation", ""),
            **common,
        )
    raise ValueError(f"Unknown card type {card_type!r} (expected 'qa', 'mcq' or 'cloze')")


def parse_json(path: Path) -> list[_Card]:
    """Parse a JSON deck file into card objects.

    Accepts schema v1 (``mcq`` and ``cloze`` entries) and schema v2, which
    adds ``qa`` cards, MCQs written as ``answer`` + ``distractors``, and the
    shared metadata keys ``id``, ``guid``, ``concept``, ``kind``,
    ``source`` and ``explanation``. Minimal v2 example::

        {
          "schema_version": 2,
          "cards": [
            {"type": "qa", "id": "la.ker.def", "kind": "recall",
             "prompt": "Define ker(T) for T: V -> W.",
             "answer": "{v in V : T(v) = 0}",
             "grading": ["Inputs from V", "T(v) = 0 in W"],
             "explanation": "The kernel lives in the domain.",
             "source": "Johnston, Def. 1.3.1"},
            {"type": "mcq", "id": "la.diag.mcq", "kind": "discriminate",
             "question": "...", "answer": "...",
             "distractors": [{"text": "...", "why_wrong": "..."}],
             "explanation": "..."}
          ],
          "retired": [ ... ]
        }

    ``retired`` (optional) lists notes that a refactor replaced. They are
    still emitted, unchanged except for a ``kunyi::retired`` tag, so that
    importing the deck tags the old notes in the learner's collection and
    they can be deleted with one search (``tag:kunyi::retired``). Each
    retired entry should carry the ``guid`` the note has in Anki.

    "id" is optional but recommended: it keys the note guid (unless an
    explicit "guid" is given), so edits and reordering keep the note's
    review history. Without either, identity falls back to position.

    Parameters
    ----------
    path:
        Path to the JSON file.

    Returns
    -------
    list[BasicCard | MCQCard | ClozeCard]
        Parsed and validated cards, followed by retired notes.

    Raises
    ------
    KeyError
        If a required field is missing from a card entry.
    ValueError
        If a card entry has an unrecognised "type" or fails validation.
    """
    with path.open(encoding="utf-8") as fh:
        data: dict[str, Any] = json.load(fh)

    cards: list[_Card] = [_parse_entry(entry) for entry in data["cards"]]
    for entry in data.get("retired", []):
        card = _parse_entry(entry)
        if RETIRED_TAG not in card.tags:
            card.tags.append(RETIRED_TAG)
        cards.append(card)
    return cards


def parse_tsv(path: Path) -> list[BasicCard]:
    """Parse a TSV file into a list of BasicCard objects.

    The first non-blank row may be a case-insensitive header starting with
    "front" and "back", followed by optional "tags" and "id" columns.
    Quotes are literal and each card occupies one line.

    Expected layout::

        front<TAB>back
        What is spaced repetition?<TAB>A technique that spaces reviews over time.

    Parameters
    ----------
    path:
        Path to the TSV file.

    Returns
    -------
    list[BasicCard]
        Parsed card objects.

    Raises
    ------
    ValueError
        If a row is invalid or contains undeclared columns.
    """
    cards: list[BasicCard] = []
    extra_columns: list[str] | None = None

    with path.open(encoding="utf-8", newline="") as fh:
        reader = csv.reader(fh, delimiter="\t", quoting=csv.QUOTE_NONE)
        for i, row in enumerate(reader, start=1):
            row = [field.strip() for field in row]
            if not any(row):
                continue
            if len(row) < 2:
                raise ValueError(f"TSV row {i} has fewer than 2 columns: {row!r}")

            if extra_columns is None:
                extra_columns = []
                if [field.lower() for field in row[:2]] == ["front", "back"]:
                    extra_columns = [field.lower() for field in row[2:]]
                    names = set(extra_columns)
                    if names - {"tags", "id"} or len(names) != len(extra_columns):
                        raise ValueError(
                            f"TSV row {i}: only 'tags' and 'id' may follow "
                            "'front' and 'back', once each"
                        )
                    continue

            if len(row) > 2 + len(extra_columns):
                raise ValueError(f"TSV row {i} has extra columns not declared in the header")
            metadata = dict(zip(extra_columns, row[2:]))
            try:
                card = BasicCard(
                    front=row[0],
                    back=row[1],
                    tags=metadata.get("tags", "").split(),
                    note_id=metadata.get("id") or None,
                )
            except ValueError as exc:
                raise ValueError(f"TSV row {i}: {exc}") from exc
            cards.append(card)

    return cards
