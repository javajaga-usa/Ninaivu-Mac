"""Reading a question: what is asked, about whom, where, when, and of what.

"When did we last go to Ooty with Paati?", "How many photos of Arjun from
2019?", "What is new this week?". A question is the gallery's search phrase with a question around it,
so it is read the way the search box reads a phrase (utils/query.py for the
dates, utils/phrase.py for people, places and kinds), after two things only
a question has:

* **what is asked** (:data:`INTENTS`): how many, when, the first or the last
  time, where, who, what is new, or simply "show me";
* **the question's own words** ("when did we"), which are not what the
  photograph shows and are taken out before searching.

Like the search box it only takes what it is sure of: a name is a person only
when it is one this viewer can already see, and anything not understood is
left in the words to search for. With the writing model downloaded, the
model may read the question as well (:func:`merge_plan`): it is good at
what a question means, and is held to the same names and
places, so it can add to what was understood and never invent a person.

Nothing here touches the database or the network.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Iterable

from ..utils import phrase, query

#: What a question can ask, as the answer is shaped for it.
INTENTS = ("count", "when", "first", "last", "where", "who", "new", "show")


# -- what is asked --------------------------------------------------------------

#: Phrases that say what is asked, in the order they are tried: the more
#: particular first ("how many" before "when", "last time" before "when").
_ASKS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("new", ("what's new", "what is new", "anything new", "new photos", "new videos",
             "recently added", "just added", "were added", "was added", "been added")),
    ("count", ("how many", "how much", "number of", "count of")),
    ("first", ("first time", "for the first time", "earliest", "first photo",
               "first picture")),
    ("last", ("last time", "most recent", "latest", "the last", "did we last", "did i last",
              "we last", "i last", "recently")),
    ("when", ("when", "what year", "which year", "what date", "which day", "what month")),
    ("where", ("where", "which place", "which places", "what place", "which city")),
    ("who", ("who", "with whom", "whom")),
)

#: Words of the question itself that are not what a photograph is of. Taken out
#: of what is searched for.
_QUESTION_WORDS = frozenset("""
    what what's whats when where who whom whose which why how many much
    is are was were be been being am do does did done have has had
    we our ours us i me my mine you your they their them he she his her it its
    go went gone going visit visited visiting see saw seen take took taken
    time times last first latest earliest recent recently most ever all any
    show find give tell list let get got there here this that these those
    can could would should please some number count of the a an to in on at
    with from for and or by about photo photos picture pictures pic pics
    photograph photographs taken new added just
""".split())


@dataclass
class Question:
    """What a question was read as."""

    asked: str
    intent: str = "show"
    text: str = ""
    people: list[tuple[int, str]] = field(default_factory=list)
    place: str = ""
    kind: str = ""
    favorites: bool = False
    window: query.Window | None = None
    #: Read by the writing model as well as by the rules.
    planned: bool = False

    def chips(self) -> list[dict[str, str]]:
        """The understood parts, for the page to show as the search box does."""
        out = [{"type": "person", "label": name, "id": str(pid)} for pid, name in self.people]
        if self.place:
            out.append({"type": "place", "label": self.place})
        if self.window is not None:
            out.append({"type": "dates", "label": self.window.label,
                        "from": self.window.date_from, "to": self.window.date_to})
        if self.kind:
            out.append({"type": "kind", "label": "Videos" if self.kind == "video" else "Photos"})
        if self.favorites:
            out.append({"type": "favorites", "label": "Favourites"})
        if self.text:
            out.append({"type": "words", "label": self.text})
        return out


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "").replace("’", "'")
    return re.sub(r"\s+", " ", text).strip()


def intent_of(text: str) -> str:
    """What the question asks (:data:`INTENTS`)."""
    lowered = " " + _norm(text).casefold() + " "
    for intent, phrases in _ASKS:
        for said in phrases:
            if re.search(rf"(?<![\w']){re.escape(said)}(?![\w'])", lowered):
                return intent
    return "show"


def _leftover(text: str) -> str:
    """What is left to search for once the question's own words are out."""
    kept = [w for w in phrase.words(text)
            if w.casefold() not in _QUESTION_WORDS and not re.fullmatch(r"\d{1,2}", w)]
    return " ".join(kept).strip(" -'")


def understand(asked: str, *, people: Iterable[tuple[int, str]] = (),
               places: Iterable[str] = (), today: date | None = None,
               southern: bool = False) -> Question:
    """Read *asked*. *people* and *places* are the ones this viewer can see."""
    people = list(people)
    places = list(places)
    asked = _norm(asked)[:500]
    q = Question(asked=asked, intent=intent_of(asked))
    text = asked.rstrip("?？!. ")
    remaining, window = query.parse(text, today=today, southern=southern)
    q.window = window
    read = phrase.parse(remaining, people=people, places=places)
    q.people = list(dict.fromkeys(read.people))
    q.place = read.place
    q.kind = read.kind
    q.favorites = read.favorites
    q.text = _leftover(read.text if read.matched else remaining)
    return q


# -- the writing model's reading ----------------------------------------------

#: What the writing model is asked to fill in when it reads a question. Held
#: to this shape by llama.cpp's grammar (runtime/llm.py).
PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "intent": {"type": "string", "enum": list(INTENTS)},
        "search": {"type": "string"},
        "people": {"type": "array", "items": {"type": "string"}},
        "place": {"type": "string"},
        "from": {"type": "string"},
        "to": {"type": "string"},
    },
    "required": ["intent", "search", "people", "place", "from", "to"],
}


def plan_messages(q: Question, people: Iterable[tuple[int, str]],
                  places: Iterable[str], today: date | None = None) -> list[dict[str, str]]:
    """The writing model's instructions for reading *q*."""
    today = today or date.today()
    names = [name for _, name in people][:300]
    towns = list(places)[:300]
    system = (
        "You read questions about a family's own photo library and turn them into a "
        "search. Reply with JSON only. Fields: intent (one of count, when, first, last, "
        "where, who, new, show); search (a few English words for what is in the photos, "
        "e.g. 'beach', 'birthday cake', 'temple'; empty if none); people (names exactly as "
        "written in the list of people, only those the question means); place (one place "
        "exactly as written in the list of places, or empty); from and to (dates as "
        "YYYY-MM-DD when the question names a time, else empty). Never invent names or "
        f"places. Today is {today.isoformat()}.")
    user = (f"People: {', '.join(names) or '(none)'}\n"
            f"Places: {', '.join(towns) or '(none)'}\n"
            f"Question: {q.asked}")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def _date(value: Any) -> date | None:
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        return None


def merge_plan(q: Question, plan: Any, *, people: Iterable[tuple[int, str]] = (),
               places: Iterable[str] = ()) -> Question:
    """Add what the writing model read in *q* to what the rules did.

    The rules win where both found something; the model's people and place
    count only when they are, word for word, ones this viewer can see; its
    dates only when they make a range. A plan that is not the right shape
    changes nothing.
    """
    if not isinstance(plan, dict):
        return q
    by_name = {_norm(name).casefold(): (int(pid), name) for pid, name in people}
    towns = {_norm(p).casefold(): p for p in places if p}
    if q.intent == "show" and plan.get("intent") in INTENTS:
        q.intent = str(plan["intent"])
    if not q.people:
        for name in plan.get("people") or []:
            hit = by_name.get(_norm(str(name)).casefold())
            if hit and hit not in q.people:
                q.people.append(hit)
    if not q.place:
        q.place = towns.get(_norm(str(plan.get("place") or "")).casefold(), "")
    if q.window is None:
        start, end = _date(plan.get("from")), _date(plan.get("to"))
        if start and not end:
            end = start
        if end and not start:
            start = end
        if start and end and start <= end and start.year >= 1826:
            q.window = query.Window(start=start, end=end,
                                    label=f"{start.isoformat()} – {end.isoformat()}")
    search = _norm(str(plan.get("search") or ""))[:80]
    if search and not q.text:
        q.text = _leftover(search)
    q.planned = True
    return q
