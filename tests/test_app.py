"""Offline tests: no request leaves the computer (see conftest.py)."""
import json
import os
import threading

import pytest


# ---------------------------------------------------------------- classification
@pytest.mark.parametrize("role, dept, tier", [
    ("CEO", "EXECUTIVE", 1),
    ("Chairperson", "EXECUTIVE", 1),
    ("Chair", "EXECUTIVE", 1),
    ("Chair of the Board", "EXECUTIVE", 1),
    ("Board Member", "EXECUTIVE", 2),
    ("Vice Chair", "EXECUTIVE", 2),
    ("Président-directeur général", "EXECUTIVE", 1),
    ("Directeur général délégué", "EXECUTIVE", 2),
    ("Membre du conseil d'administration", "EXECUTIVE", 2),
    ("Directrice des ressources humaines", "PEOPLE", 2),
    ("VP Engineering", "ENGINEERING", 2),
    ("Vice President, Sales", "SALES", 2),
    ("Head of Design", "PRODUCT", 3),
    ("Responsable comptabilité", "FINANCE", 3),
    ("Ingénieure logiciel", "ENGINEERING", 4),
    ("Développeuse web", "ENGINEERING", 4),
    ("Juriste", "FINANCE", 4),
    ("Chef de produit", "PRODUCT", 3),
    ("Product Owner", "PRODUCT", 4),
    ("Executive Assistant to the CEO", "EXECUTIVE", 4),
    ("Assistante du président", "EXECUTIVE", 4),
    ("Account Executive", "SALES", 4),
    ("Product Marketing Manager", "SALES", 3),
    ("Engineering Manager", "ENGINEERING", 3),
    ("Leadership Coach", "OTHER", 4),
])
def test_classify_role(A, role, dept, tier):
    assert A.classify_role(role) == (getattr(A, dept), tier)


@pytest.mark.parametrize("text, tier", [
    ("Assistant Manager", 3), ("Assistant Vice President", 2), ("Directeur général adjoint", 2),
    ("Directrice générale", 1), ("Team Leader", 3), ("CFO, Assistant to the CEO", 1),
])
def test_tier_from_text(A, text, tier):
    assert A.tier_from_text(text) == tier


def test_classify_endpoint(client):
    r = client.post("/api/classify", json={"role": "Directrice financière"})
    assert r.status_code == 200
    assert r.json()["department"] == "Finance & Legal" and r.json()["tier"] == 2


# ---------------------------------------------------------------- input & data cleaning
@pytest.mark.parametrize("raw, name", [
    ("https://www.linkedin.com/company/acme-corp/", "Acme Corp"),
    ("https://fr.linkedin.com/company/airbus?x=1", "Airbus"),
    ("linkedin.com/company/siemens/people/", "Siemens"),
    ("Apple", "Apple"),
    ("https://www.linkedin.com/company/soci%C3%A9t%C3%A9-x/", "Société X"),
])
def test_parse_company_input(A, raw, name):
    assert A.parse_company_input(raw)["name"] == name


def test_photos_use_https(A):
    assert A.wikimedia_photo("http://commons.wikimedia.org/wiki/Special:FilePath/A.jpg").startswith("https://")


def test_html_entities_are_decoded(A):
    p = A.make_person("AT&amp;T Person", "VP &gt; Sales", sources=["Web"], snippet="5 &lt; 6")
    assert (p["name"], p["role"], p["snippet"]) == ("AT&T Person", "VP > Sales", "5 < 6")


def test_email_is_validated_never_guessed(A):
    assert A.make_person("Ann Lee", "Dev", sources=["CSV"], email="Ann.Lee@Example.com")["email"] == "ann.lee@example.com"
    assert A.make_person("Ann Lee", "Dev", sources=["CSV"], email="not an email")["email"] == ""
    assert A.make_person("Ann Lee", "Dev", sources=["Web"])["email"] == ""


L = "https://www.linkedin.com/in/ann-lee/"


@pytest.mark.parametrize("title, body, expected", [
    ("Ann Lee - CFO - Acme | LinkedInBob Ray - Janitor - Acme | LinkedIn", "Ann.. Bob..", ("Ann Lee", "CFO", "")),
    ("Ann Lee - CFO of Acme in North ...Bob Ray - Janitor", "mix", ("Ann Lee", "CFO", "")),
    ("Ann Lee - CFO - Acme | LinkedIn", "bio", ("Ann Lee", "CFO", "bio")),
    ("Ann Lee - CFO at Acme ...", "bio", ("Ann Lee", "CFO", "bio")),
])
def test_parse_linkedin_result(A, title, body, expected):
    p = A.parse_linkedin_result({"url": L, "title": title, "content": body}, "Acme", A.SALES, "Web")
    assert (p["name"], p["role"], p["snippet"]) == expected


@pytest.mark.parametrize("url, title, body", [
    # The company name is only the person's own name, in the title, the snippet and the URL.
    ("https://es.linkedin.com/in/acme-benites-338863234", "Acme Benites - -- | LinkedIn",
     "Mira el perfil de Acme Benites en LinkedIn, una red profesional."),
    ("https://www.linkedin.com/in/iacme", "iAcme ACME - Netsurfer | LinkedIn",
     "Netsurfer \u00b7 Experience: Clear/Dark \u00b7 View iAcme ACME's profile on LinkedIn."),
    # Only inside another word.
    ("https://www.linkedin.com/in/ann-lee/", "Ann Lee - CFO - Acmetronics | LinkedIn", "bio"),
])
def test_linkedin_result_from_another_company_is_dropped(A, url, title, body):
    assert A.parse_linkedin_result({"url": url, "title": title, "content": body}, "Acme", A.SALES, "Web") is None


def test_linkedin_result_found_through_the_snippet(A):
    p = A.parse_linkedin_result({"url": L, "title": "Ann Lee - Founder | LinkedIn",
                                 "content": "Acme is a startup building security tools."}, "Acme", A.SALES, "Web")
    assert p["name"] == "Ann Lee"


# ---------------------------------------------------------------- mapping with SearXNG
def test_map_with_searxng(client, searx):
    r = client.post("/api/map", json={"company": "https://www.linkedin.com/company/acme/",
                                      "search_provider": "searxng", "searxng_url": searx.url,
                                      "search_depth": "standard"})
    d = r.json()
    assert r.status_code == 200
    assert len(searx.calls) == 28
    assert {c[2] for c in searx.calls} == {"1", "2"}
    assert d["stats"]["total"] == 30  # Wikidata stub + 28 unique profiles + 1 duplicate merged
    assert [p["role"] for p in d["people"] if p["name"] == "Dup Person"] == ["Head of Sales"]
    assert not any(p["name"] == "Other" for p in d["people"])  # works elsewhere: rejected
    assert d["linkedin_slug"] == "acme"


def test_searxng_json_disabled(client, searx):
    searx.mode = "403"
    d = client.post("/api/map", json={"company": "Acme", "search_provider": "searxng", "searxng_url": searx.url}).json()
    assert (d["stats"]["total"], d["search"]["ok"]) == (1, False)
    assert "403" in d["search"]["message"]


def test_searxng_offline_is_not_blocking(client):
    d = client.post("/api/map", json={"company": "Acme", "search_provider": "searxng",
                                      "searxng_url": "http://127.0.0.1:9"}).json()
    assert (d["stats"]["total"], d["search"]["ok"]) == (1, False)
    assert d["search"]["message"]


def test_map_keeps_current_chart(client):
    current = [{"name": "Manual Person", "role": "Head of Data", "sources": ["Manual"], "notes": "keep me",
                "email": "m@example.com", "tier": 3, "department": "Engineering & IT", "department_explicit": True}]
    d = client.post("/api/map", json={"company": "Acme", "search_provider": "off", "current": current}).json()
    p = next(p for p in d["people"] if p["name"] == "Manual Person")
    assert (p["sources"], p["notes"], p["email"]) == (["Manual"], "keep me", "m@example.com")


def test_builtin_search_reports_blocking(A, monkeypatch):
    def fake(rows):
        def search(query, page):
            return rows
        search.unresponsive = set()
        return search
    monkeypatch.setattr(A, "builtin_search_fn", lambda: fake([]))
    _, status = A.run_web_search("Acme", "builtin", None)
    assert status["ok"] is False and "blocking" in status["message"]
    monkeypatch.setattr(A, "builtin_search_fn", lambda: fake([{"url": L, "title": "Ann Lee - CFO - Acme | LinkedIn", "content": "bio"}]))
    A._SEARCH_CACHE.clear()
    _, status = A.run_web_search("Acme", "builtin", None)
    assert (status["ok"], status["count"]) == (True, 1)


# ---------------------------------------------------------------- import
def _import(client, body, name="x.csv", current="[]"):
    r = client.post("/api/import-csv", files={"file": (name, body)}, data={"current": current})
    return r.status_code, r.json()


def test_import_sample_and_dedup(client, root):
    raw = open(os.path.join(root, "sample_team.csv"), "rb").read()
    status, d = _import(client, raw)
    assert (status, d["count"]) == (200, 14)
    _, again = _import(client, raw, current=json.dumps(d["people"]))
    assert again["count"] == 14
    _, from_json = _import(client, json.dumps({"people": d["people"]}).encode(), "export.json")
    key = lambda p: (p["name"], p["role"], p["department"], p["tier"])  # noqa: E731
    assert sorted(map(key, from_json["people"])) == sorted(map(key, d["people"]))


def test_import_french_windows_csv(client, A):
    _, d = _import(client, "nom;poste;département\nÉlodie Roux;Développeuse;IT\n".encode("cp1252"))
    assert (d["people"][0]["name"], d["people"][0]["department"]) == ("Élodie Roux", A.ENGINEERING)


def test_import_email_and_notes_columns(client):
    _, d = _import(client, b"name,role,courriel,commentaire\nAnn Lee,Dev,ann@example.com,met in May\n")
    p = d["people"][0]
    assert (p["email"], p["notes"], p["snippet"]) == ("ann@example.com", "met in May", "")


@pytest.mark.parametrize("body, name, expected", [
    (b"name\nAlice Wonder\nBob Builder\n", "x.csv", 2),
    (b"name,role\nAlice,Dev\n\n,\n", "x.csv", 1),
    (b"foo,bar\n1,2\n", "x.csv", 0),
    (b'name,role,snippet\n"Smith, Ann",Dev,"a; b; c"\n', "x.csv", 1),
])
def test_import_shapes(client, body, name, expected):
    status, d = _import(client, body, name)
    assert status == 200 and d["count"] == expected


@pytest.mark.parametrize("body, name", [(b"", "x.csv"), (b"{oops", "a.json")])
def test_import_rejects_bad_files(client, body, name):
    assert _import(client, body, name)[0] == 400


def test_import_drops_unsafe_links(client):
    _, d = _import(client, b"name,role,url,photo\nEve,Dev,javascript:alert(1),javascript:x\n")
    assert (d["people"][0]["url"], d["people"][0]["photo"]) == ("", "")


def test_import_ignores_junk_current(client):
    status, d = _import(client, b"name,role\nAl,Dev\n", current='["x",{"name":null},5]')
    assert (status, d["count"]) == (200, 1)


# ---------------------------------------------------------------- security & packaging
def test_other_websites_are_refused(client, A, monkeypatch):
    monkeypatch.setattr(A, "LOCAL_ONLY", True)
    local = {"host": "127.0.0.1:8000"}
    assert client.get("/api/config", headers=local).status_code == 200
    assert client.get("/api/config", headers={**local, "sec-fetch-site": "cross-site"}).status_code == 403
    assert client.get("/api/config", headers={**local, "origin": "https://evil.example"}).status_code == 403
    assert client.get("/api/config", headers={"host": "evil.example:8000"}).status_code == 403  # DNS rebinding
    assert client.get("/api/config", headers={**local, "origin": "http://127.0.0.1:8000"}).status_code == 200
    assert client.get("/", headers={"host": "evil.example"}).status_code == 200  # the page itself holds no data


def test_static_files_are_served(client):
    assert client.get("/").status_code == 200
    assert client.get("/static/vendor/d3.min.js").status_code == 200


def test_demo_company_is_valid(client, A):
    demo = client.get("/static/demo.json").json()
    assert demo["demo"] and len(demo["people"]) >= 30
    assert all(p["sources"] == ["Demo"] and p["id"] and p["tier"] in (1, 2, 3, 4) for p in demo["people"])
    assert len({p["id"] for p in demo["people"]}) == len(demo["people"])


def test_main_opens_the_browser(A, monkeypatch):
    opened = []
    done = threading.Event()
    monkeypatch.setattr(A.webbrowser, "open", opened.append)
    monkeypatch.setattr(A.uvicorn, "run", lambda *a, **k: done.wait(2.5))
    A.main(["--port", "8000"])
    assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:")
    assert A.LOCAL_ONLY is True
