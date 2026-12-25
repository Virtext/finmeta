"""3.0: the assistant turns a sentence into a proposal. It never writes anything itself."""
from __future__ import annotations

import json

import httpx
import pytest
import respx
import yaml

from finmeta.engine import scan_store
from finmeta.engine.scan_store import Finding
from test_activity_api import _client, ctx_factory  # noqa: F401 -- fixture
from test_health_28 import _dto, _match_ctx

URL = "http://llm:8080/v1/chat/completions"


@pytest.fixture
def assistant(ctx_factory):  # noqa: F811
    ctx = ctx_factory()
    doc = yaml.safe_load(ctx._config_path.read_text())
    doc["libraries"]["Shows"] = {**doc["libraries"]["Movies"], "type": "tvshows"}
    doc["assistant"] = {"enabled": True, "url": "http://llm:8080/v1", "model": "local"}
    ctx.put_config(yaml.safe_dump(doc))
    return ctx


def _says(content):
    if not isinstance(content, str):
        content = json.dumps(content)
    return respx.post(URL).mock(return_value=httpx.Response(
        200, json={"choices": [{"message": {"role": "assistant", "content": content}}]}))


def _ask(ctx, text="make something"):
    with _client(ctx) as client:
        return client.post("/api/assistant", json={"text": text})


GOOD = {"action": "collection", "reply": "Here you go.", "name": "90s horror", "library": "Movies",
        "filter": {"genres": ["Horror"], "year_from": 1990, "year_to": 1999}}


@respx.mock
def test_a_sentence_becomes_a_collection_proposal_and_nothing_is_saved(assistant):
    _says(GOOD)
    before = assistant._config_path.read_text()
    r = _ask(assistant)
    assert r.status_code == 200, r.text
    assert r.json() == {"reply": "Here you go.", "action": "collection", "proposal": {
        "type": "filter", "name": "90s horror", "library": "Movies",
        "filter": {"genres": ["Horror"], "year_from": 1990, "year_to": 1999}}}
    assert assistant._config_path.read_text() == before


@respx.mock
@pytest.mark.parametrize("wrap", ["```json\n%s\n```", "<think>maybe {\"action\": 1}</think>\n%s", "Sure!\n%s\nEnjoy"])
def test_json_is_found_inside_chatter(assistant, wrap):
    _says(wrap % json.dumps(GOOD))
    assert _ask(assistant).json()["action"] == "collection"


@respx.mock
def test_a_playlist_leaves_the_user_to_be_chosen(assistant):
    _says({"action": "playlist", "reply": "ok", "name": "Short", "library": "Movies", "limit": 10,
           "sort": "year_desc", "filter": {"min_rating": 7}})
    assert _ask(assistant).json()["proposal"] == {
        "name": "Short", "library": "Movies", "limit": 10, "sort": "year_desc", "filter": {"min_rating": 7.0}}


@respx.mock
@pytest.mark.parametrize("action", ["plan", "scan"])
def test_plan_and_scan_can_be_proposed(assistant, action):
    _says({"action": action, "reply": "ok", "library": "Movies"})
    assert _ask(assistant).json()["proposal"] == {"action": action, "library": "Movies"}


@respx.mock
@pytest.mark.parametrize("answer", [
    {"action": "apply", "reply": "x", "library": "Movies"},
    {**GOOD, "library": "Nope"},
    {**GOOD, "filter": {}},
    {**GOOD, "filter": {"color": "red"}},
    {**GOOD, "name": ""},
    {**GOOD, "action": "playlist", "library": "Shows"},
    {**GOOD, "action": "playlist", "sort": "random"},
    {"action": "scan", "reply": "x", "library": "Nope"},
    [1, 2], "I cannot do that.", "",
])
def test_an_answer_finmeta_cannot_use_is_not_passed_on(assistant, answer):
    _says(answer)
    r = _ask(assistant)
    assert r.status_code == 502 and "proposal" not in r.json(), r.text


@respx.mock
def test_only_library_names_and_counts_are_sent(assistant):
    db = assistant.db_path
    scan_store.start_scan(db, "s", library=None, tier=1)
    scan_store.add_findings(db, "s", [Finding(
        library="Movies", item_id="m1", item_name="Secret Title", media_type="movie",
        check_code="artwork.missing.poster", severity="error", fix_kind="apply_item",
        detail={"path": "/media/Secret Title"})])
    scan_store.bump_items_scanned(db, "s", 10)
    scan_store.finish_scan(db, "s", "ok")
    route = _says({"action": "answer", "reply": "Start with posters."})
    assert _ask(assistant, "what first?").json() == {
        "reply": "Start with posters.", "action": "answer", "proposal": None}
    sent = route.calls.last.request
    body = sent.content.decode()
    assert "what first?" in body and "Movies" in body and "artwork.missing.poster" in body
    assert "Secret Title" not in body and "/media" not in body and "/tmp" not in body
    assert "authorization" not in sent.headers


@respx.mock
def test_the_key_is_sent_but_never_shown(assistant):
    assistant.secrets.set("assistant_key", "sk-very-secret-value")
    respx.post(URL).mock(return_value=httpx.Response(401, text="bad key sk-very-secret-value"))
    r = _ask(assistant)
    assert r.status_code == 502 and "sk-very-secret-value" not in r.text and "401" in r.text
    assert respx.calls.last.request.headers["authorization"] == "Bearer sk-very-secret-value"


@respx.mock
def test_a_model_server_that_is_down_is_explained(assistant):
    respx.post(URL).mock(side_effect=httpx.ConnectError("refused"))
    assert _ask(assistant).status_code == 502


def test_off_by_default_and_needs_text(ctx_factory, assistant):  # noqa: F811
    assert _ask(assistant, "  ").status_code == 422
    assert _ask(assistant, "x" * 2001).status_code == 422
    off = ctx_factory(dry_run=False)
    assert off.config.assistant.enabled is False
    assert _ask(off).status_code == 409


@respx.mock
def test_models_are_listed_for_the_setup(assistant):
    respx.get("http://llm:8080/v1/models").mock(return_value=httpx.Response(
        200, json={"data": [{"id": "b"}, {"id": "a"}]}))
    with _client(assistant) as client:
        assert client.get("/api/assistant/models").json() == {"models": ["a", "b"]}
    assert respx.calls.last.request.headers["anthropic-version"]  # Claude's docs require it


@pytest.mark.parametrize("url", ["file:///etc/passwd", "llm:8080", "ftp://x"])
def test_only_web_addresses(url):
    from finmeta.config.models import AssistantConfig
    with pytest.raises(ValueError):
        AssistantConfig(url=url)


# -- answers real models give -------------------------------------------------

@respx.mock
@pytest.mark.parametrize("action", ["collection", "playlist"])
def test_fields_packed_under_the_action_are_found(assistant, action):
    """What a real local model answered: {"action": "collection", "collection": {"name": ...}}."""
    inner = {k: v for k, v in GOOD.items() if k not in ("action", "reply")}
    _says({"action": action, "reply": "ok", action: inner})
    got = _ask(assistant).json()["proposal"]
    assert (got["name"], got["library"], got["filter"]) == ("90s horror", "Movies", GOOD["filter"])


@respx.mock
@pytest.mark.parametrize("answer, library", [
    ({**GOOD, "library": None}, "Movies"),                         # not said: the first one that fits
    ({**GOOD, "library": "movies"}, "Movies"),                     # other capitals
    ({**GOOD, "action": "playlist", "library": ""}, "Movies"),     # shows cannot be in a playlist
])
def test_a_library_the_user_did_not_name_is_filled_in(assistant, answer, library):
    _says(answer)
    r = _ask(assistant)
    assert r.status_code == 200, r.text
    assert r.json()["proposal"]["library"] == library


INNER = {k: v for k, v in GOOD.items() if k not in ("action", "reply")}


@respx.mock
@pytest.mark.parametrize("content", [
    json.dumps({"action": "collection", "proposal": INNER}),
    json.dumps({"action": "collection", "parameters": INNER}),
    json.dumps({**GOOD, "action": "Collection"}),
    [{"type": "text", "text": json.dumps(GOOD)}],       # content in parts instead of one text
])
def test_other_ways_models_write_the_same_answer(assistant, content):
    route = respx.post(URL).mock(return_value=httpx.Response(
        200, json={"choices": [{"message": {"content": content}}]}))
    r = _ask(assistant)
    assert r.status_code == 200, r.text
    assert r.json()["action"] == "collection" and r.json()["proposal"]["filter"] == GOOD["filter"]
    assert route.call_count == 1


@respx.mock
@pytest.mark.parametrize("bad", [
    {**GOOD, "filter": {"genres": "Horror"}}, {**GOOD, "filter": {**GOOD["filter"], "mood": "dark"}},
    {"name": "collection", "arguments": INNER}, str(GOOD), "Sure, I will do that!", "", None,
])
def test_the_model_gets_one_chance_to_correct_itself(assistant, bad):
    texts = [bad if isinstance(bad, str) or bad is None else json.dumps(bad), json.dumps(GOOD)]
    route = respx.post(URL).mock(side_effect=[httpx.Response(
        200, json={"choices": [{"message": {"content": t}}]}) for t in texts])
    r = _ask(assistant)
    assert r.status_code == 200, r.text
    assert r.json()["proposal"]["filter"] == GOOD["filter"]
    said = json.loads(route.calls.last.request.content)["messages"]
    assert [m["role"] for m in said] == ["system", "user", "assistant", "user"]
    assert all(m["content"] for m in said)              # some services refuse an empty message


@respx.mock
def test_the_model_is_asked_twice_at_most(assistant):
    route = _says("no idea")
    assert _ask(assistant).status_code == 502
    assert route.call_count == 2


@respx.mock
def test_an_error_from_the_model_server_is_not_asked_again(assistant):
    route = respx.post(URL).mock(return_value=httpx.Response(429, text="slow down"))
    assert _ask(assistant).status_code == 502
    assert route.call_count == 1


# -- suggesting the right match ------------------------------------------------

HITS = [{"id": 11, "title": "Wrong Film", "release_date": "2005-01-01", "overview": "No."},
        {"id": 22, "title": "Right Film", "release_date": "1999-01-01", "overview": "Yes.", "poster_path": "/p.jpg"}]


@pytest.fixture
def matcher(assistant, monkeypatch):
    doc = yaml.safe_load(assistant._config_path.read_text())
    doc["assistant"]["suggest_matches"] = True
    assistant.put_config(yaml.safe_dump(doc))
    dto = _dto(None)
    dto["Path"] = "/media/private/Rgt.Flm.1999.x264/rgt.flm.mkv"
    tmdb = _match_ctx(assistant, monkeypatch, dto)
    tmdb.search_movies.side_effect = lambda q, **_: HITS if q == "Right Film" else []
    yield assistant
    respx.mock.clear()  # routes made in a fixture outlive @respx.mock


def _answers(*answers):
    return respx.post(URL).mock(side_effect=[httpx.Response(
        200, json={"choices": [{"message": {"content": json.dumps(a)}}]}) for a in answers])


def _suggest(ctx, item="m1"):
    with _client(ctx) as client:
        return client.post(f"/api/assistant/match/{item}")


@respx.mock
def test_the_model_picks_among_real_tmdb_titles_and_nothing_is_changed(matcher):
    route = _answers({"titles": ["Right Film"]}, {"tmdb_id": 22, "why": "Same name and year."})
    r = _suggest(matcher)
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["suggestion"]["tmdb_id"] == 22 and got["suggestion"]["year"] == "1999"
    assert got["why"] == "Same name and year."
    assert matcher.overrides.id_fixes() == {}
    sent = route.calls[0].request.content.decode()
    assert "Rgt.Flm.1999.x264" in sent and "/media" not in sent and "private" not in sent


@respx.mock
@pytest.mark.parametrize("pick", [None, 999, "22; drop", True, [22]])
def test_an_id_tmdb_did_not_give_is_never_suggested(matcher, pick):
    _answers({"titles": ["Right Film"]}, {"tmdb_id": pick, "why": "x"})
    r = _suggest(matcher)
    assert r.status_code == 200, r.text
    assert r.json()["suggestion"] is None


@respx.mock
def test_no_tmdb_hits_means_no_suggestion_and_no_second_question(matcher):
    route = _answers({"titles": ["Nothing Like It", 5, {"a": 1}]})
    assert _suggest(matcher).json()["suggestion"] is None
    assert route.call_count == 1


@respx.mock
def test_a_title_already_fixed_is_not_asked_about(matcher):
    route = _answers()
    matcher.overrides.set_id_fix("m1", "", "22")
    got = _suggest(matcher).json()
    assert got["fixed_id"] == "22" and got["suggestion"] is None and route.call_count == 0


def test_titles_are_only_sent_after_a_separate_yes(assistant):
    assert assistant.config.assistant.suggest_matches is False
    r = _suggest(assistant)
    assert r.status_code == 409 and "match" in r.text


@respx.mock
def test_the_chat_can_point_to_the_match_list_only_when_it_is_on(assistant, matcher):
    route = _says({"action": "fix_matches", "reply": "ok"})
    assert _ask(matcher).json()["proposal"] == {"action": "fix_matches"}
    assert "fix_matches" in route.calls.last.request.content.decode()


@respx.mock
def test_the_chat_does_not_offer_the_match_list_when_it_is_off(assistant):
    route = _says({"action": "fix_matches", "reply": "ok"})
    assert _ask(assistant).status_code == 502
    assert "fix_matches" not in route.calls[0].request.content.decode()


# -- follow-up questions -------------------------------------------------------

@respx.mock
def test_earlier_messages_go_along_with_a_follow_up(assistant):
    route = _says(GOOD)
    history = [{"role": "user", "text": "horror from the 90s"}, {"role": "assistant", "text": json.dumps(GOOD)}]
    with _client(assistant) as client:
        r = client.post("/api/assistant", json={"text": "make it the 80s", "history": history})
    assert r.status_code == 200, r.text
    sent = json.loads(route.calls.last.request.content)["messages"]
    assert [(m["role"], m["content"]) for m in sent[1:]] == [
        ("user", "horror from the 90s"), ("assistant", json.dumps(GOOD)), ("user", "make it the 80s")]


@pytest.mark.parametrize("history", [[{"role": "system", "text": "x"}], [{"role": "user", "text": "x"}] * 21,
                                     [{"role": "user", "text": "x" * 8001}]])
def test_history_cannot_replace_the_instructions_or_grow_without_end(assistant, history):
    with _client(assistant) as client:
        assert client.post("/api/assistant", json={"text": "x", "history": history}).status_code == 422


# -- one title: explain it, correct it -----------------------------------------

@pytest.fixture
def space(matcher, monkeypatch):
    """A film with a rating for all ages, on a server that has two libraries."""
    dto = _dto("62", Name="Space Film", ProductionYear=1968, OfficialRating="G", Genres=["Adventure"],
               Path="/media/private/Space Film (1968)/space.mkv")
    tmdb = _match_ctx(matcher, monkeypatch, dto)
    tmdb.movie_details.side_effect = lambda i, language=None: {
        "id": i, "title": "Space Film", "release_date": "1968-04-02", "overview": "A monolith.",
        "genres": [{"name": "Science Fiction"}],
        "release_dates": {"results": [{"iso_3166_1": c, "release_dates": [{"certification": v}]}
                                      for c, v in (("US", "G"), ("DE", "12"))]}}
    respx.get("http://jf/Library/VirtualFolders").mock(return_value=httpx.Response(200, json=[
        {"Name": "Movies", "ItemId": "lib1", "CollectionType": "movies", "Locations": ["/media/private"]},
        {"Name": "Songs", "ItemId": "lib2", "CollectionType": "music", "Locations": ["/music"]}]))
    matcher.space_dto = dto
    return matcher


ABOUT = {"action": "title", "reply": "I will look.", "title": "Space Film", "year": 1968}


@respx.mock
def test_a_title_is_looked_up_explained_and_a_correction_proposed(space):
    route = _answers(ABOUT, {"reply": "Rated G, for all ages.", "nr": 1, "fields": {"mpaa": "DE-12"}, "wrong_match": False})
    r = _ask(space, "why is Space Film with the kids films?")
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["action"] == "title" and got["reply"] == "Rated G, for all ages."
    p = got["proposal"]
    assert (p["item_id"], p["name"], p["library"]) == ("m1", "Space Film", "Movies")
    assert p["fields"] == {"mpaa": "DE-12"} and p["current"]["mpaa"] == "G" and p["match"] is None
    assert space.overrides.field_locks("m1") == {}      # nothing is saved by asking
    facts = route.calls.last.request.content.decode()
    assert '\\"DE\\": \\"12\\"' in facts and "Science Fiction" in facts and "Space Film (1968)" in facts
    assert "private" not in facts and "/media" not in facts


@respx.mock
def test_the_answer_is_asked_for_in_the_language_of_the_question(space):
    """Earlier messages in another language otherwise pull the answer over to theirs."""
    route = _answers({**ABOUT, "language": "English"}, {"reply": "x", "nr": 1, "fields": {}})
    _ask(space)
    assert '\\"write the reply in\\": \\"English\\"' in route.calls.last.request.content.decode()


@respx.mock
def test_a_question_about_a_title_needs_no_proposal(space):
    _answers(ABOUT, {"reply": "All is well.", "nr": 1, "fields": {}, "wrong_match": False})
    got = _ask(space).json()
    assert got["reply"] == "All is well." and got["proposal"] is None


@respx.mock
def test_a_value_that_is_there_already_is_no_change(space):
    _answers(ABOUT, {"reply": "x", "nr": 1, "fields": {"mpaa": "G", "genres": ["Adventure"]}})
    assert _ask(space).json()["proposal"] is None


@respx.mock
def test_a_wrong_match_gets_the_right_title_proposed(space, monkeypatch):
    space.space_dto["ProviderIds"] = {}
    _match_ctx(space, monkeypatch, space.space_dto).search_movies.side_effect = lambda q, **_: HITS
    _answers(ABOUT, {"reply": "Wrong film.", "nr": 1, "wrong_match": True},
             {"titles": ["Right Film"]}, {"tmdb_id": 22, "why": "Same year."})
    p = _ask(space).json()["proposal"]
    assert p["match"]["tmdb_id"] == 22 and p["fields"] == {}
    assert space.overrides.id_fixes() == {}


@respx.mock
def test_a_title_the_server_does_not_have(space, monkeypatch):
    respx.get("http://jf/Items").mock(return_value=httpx.Response(200, json={"Items": [], "TotalRecordCount": 0}))
    route = _answers(ABOUT, {"reply": "Not on the server.", "nr": None, "fields": {}})
    got = _ask(space).json()
    assert got["reply"] == "Not on the server." and got["proposal"] is None
    assert route.call_count == 2


@respx.mock
def test_a_correction_the_nfo_cannot_hold_goes_back_to_the_model(space):
    route = _answers(ABOUT, {"reply": "x", "nr": 1, "fields": {"runtime": 5}},
                     {"reply": "y", "nr": 1, "fields": {"premiered": "1968-04-02"}})
    assert _ask(space).json()["proposal"]["fields"] == {"premiered": "1968-04-02"}
    assert "runtime" in route.calls.last.request.content.decode()


@respx.mock
def test_the_user_is_told_when_finmeta_does_not_write_the_metadata(space, monkeypatch):
    doc = yaml.safe_load(space._config_path.read_text())
    doc["libraries"]["Movies"].update(enabled=True, metadata={"enabled": False})
    space.put_config(yaml.safe_dump(doc))
    monkeypatch.setattr(space._cfg.server, "url", "http://jf")
    _answers(ABOUT, {"reply": "x", "nr": 1, "fields": {"mpaa": "PG"}})
    assert "metadata" in _ask(space).json()["proposal"]["not_written"]


@respx.mock
def test_a_collection_the_user_mentions_is_checked(space, monkeypatch):
    from finmeta.jellyfin_client.client import JellyfinClient
    from finmeta.jellyfin_client.types import Item
    monkeypatch.setattr(JellyfinClient, "get_collections", lambda self: [
        Item(id="c1", name="Kids Films", type="BoxSet"), Item(id="c2", name="Private List", type="BoxSet")])
    route = _answers({**ABOUT, "place": "kids films"}, {"reply": "x", "nr": 1, "fields": {}})
    assert _ask(space).status_code == 200
    facts = route.calls.last.request.content.decode()
    assert "Kids Films" in facts and "Private List" not in facts


@respx.mock
def test_titles_are_not_looked_up_without_the_switch(assistant):
    route = _says(ABOUT)
    assert _ask(assistant).status_code == 502
    assert "match suggestions" in route.calls[0].request.content.decode()


@respx.mock
@pytest.mark.parametrize("action", ["delete", "remove", "delete_title", "move"])
def test_the_assistant_can_never_delete(space, action):
    route = _says({"action": action, "reply": "Deleting it.", "title": "Space Film", "item_id": "m1"})
    assert _ask(space, "delete Space Film").status_code == 502
    assert {c.request.method for c in respx.calls if c.request.url.host == "jf"} <= {"GET"}
    assert route.call_count == 2


@respx.mock
def test_a_model_that_is_too_slow_is_explained_and_not_asked_again(assistant):
    """A local server may need minutes to load a model before its first answer."""
    route = respx.post(URL).mock(side_effect=httpx.ReadTimeout("timed out"))
    r = _ask(assistant)
    assert r.status_code == 502 and route.call_count == 1
    assert "300 seconds" in r.text and "loading" in r.text
