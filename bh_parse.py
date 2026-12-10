#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
bh_parse.py — вывод учёток AS-REP / Kerberoastable напрямую из Neo4j (back-end BloodHound LE/CE).

Только Neo4j, файлы/архивы не читает.

Примеры:
  python3 bh_parse.py -u neo4j -p bloodhound --asrep --kerberos
  python3 bh_parse.py -u neo4j -p bloodhound --kerberos --active-only --names-only
  python3 bh_parse.py --uri bolt://10.0.0.5:7687 -u neo4j -p bloodhound --db neo4j --asrep

Пароль: -p / NEO4J_PASSWORD (env) / запрос в консоли.
Подключение: сначала официальный драйвер (Bolt), при неудаче — HTTP API Neo4j 4.x
(http://host:7474, /db/{db}/tx/commit и legacy /db/data/transaction/commit).
"""

import argparse
import getpass
import os
import sys

try:
    import requests
except ImportError:
    requests = None


# ---------------------------------------------------------------------------
# Поиск значений без учёта регистра ключей (BloodHound: dontreqpreauth /
# doesnotrequirepreauth, Properties/properties и т.п.).
# ---------------------------------------------------------------------------

def ci_get(d, key, default=None):
    if not isinstance(d, dict):
        return default
    low = key.lower()
    for k, v in d.items():
        if k.lower() == low:
            return v
    return default


def norm_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y")
    return bool(v)


# ---------------------------------------------------------------------------
# Разбор одной записи (формы: dict со "Name"/"Type"/"Properties").
# ---------------------------------------------------------------------------

USER_QUERY = """
MATCH (n:User)
RETURN n.name AS name, n.domain AS domain, n.objectid AS objectid,
       n.dontreqpreauth AS dontreqpreauth, n.doesnotrequirepreauth AS doesnotrequirepreauth,
       n.enabled AS enabled, n.lockedout AS lockedout,
       n.passwordneverexpires AS passwordneverexpires,
       n.serviceprincipalnames AS serviceprincipalnames,
       n.kerberoastable AS kerberoastable, n.samaccounttype AS samaccounttype,
       n.lastlogondate AS lastlogondate, n.pwdlastset AS pwdlastset,
       n.distinguishedname AS distinguishedname
"""

COMPUTER_QUERY = """
MATCH (n:Computer)
RETURN n.name AS name, n.domain AS domain, n.objectid AS objectid,
       n.enabled AS enabled, n.lockedout AS lockedout,
       n.passwordneverexpires AS passwordneverexpires,
       n.serviceprincipalnames AS serviceprincipalnames,
       n.kerberoastable AS kerberoastable, n.samaccounttype AS samaccounttype,
       n.lastlogondate AS lastlogondate, n.pwdlastset AS pwdlastset,
       n.distinguishedname AS distinguishedname
"""


def parse_account(rec):
    props = ci_get(rec, "Properties")
    if not isinstance(props, dict):
        props = ci_get(rec, "properties")
    if not isinstance(props, dict):
        props = rec

    name = (
        ci_get(rec, "Name")
        or ci_get(props, "name")
        or ci_get(props, "samaccountname")
        or ci_get(props, "displayname")
        or ci_get(rec, "ObjectIdentifier")
        or ci_get(props, "objectid")
    )
    if name is None:
        return None

    obj_type = (ci_get(rec, "Type") or ci_get(props, "type") or "").strip().lower()
    sam_type = ci_get(props, "samaccounttype")
    is_machine = (
        obj_type == "computer"
        or str(name).endswith("$")
        or sam_type in (805306369, "805306369", 0x30000001, "MACHINE_ACCOUNT")
    )

    spns = ci_get(props, "serviceprincipalnames")
    if isinstance(spns, str):
        spns = [s.strip() for s in spns.split(",") if s.strip()]
    elif not isinstance(spns, list):
        spns = []

    asrep = norm_bool(ci_get(props, "dontreqpreauth") or ci_get(props, "doesnotrequirepreauth"))
    kerb = norm_bool(ci_get(props, "kerberoastable"))
    if not kerb and spns:
        kerb = True

    enabled = ci_get(props, "enabled")
    lockedout = ci_get(props, "lockedout")
    pne = ci_get(props, "passwordneverexpires")

    return {
        "name": str(name),
        "obj_type": obj_type,
        "is_machine": is_machine,
        "asrep": asrep,
        "kerb": kerb,
        "spns": spns,
        "enabled": norm_bool(enabled) if enabled is not None else None,
        "lockedout": norm_bool(lockedout) if lockedout is not None else None,
        "password_never_expires": norm_bool(pne) if pne is not None else None,
        "last_pwd_set": ci_get(props, "lastlogondate") or ci_get(props, "pwdlastset"),
        "objectid": ci_get(rec, "ObjectIdentifier") or ci_get(props, "objectid"),
    }


# ---------------------------------------------------------------------------
# Neo4j: драйвер (Bolt), фолбэк — HTTP API (requests).
# ---------------------------------------------------------------------------

def _neo4j_rows_driver(uri, auth, database, query):
    from neo4j import GraphDatabase

    driver = GraphDatabase.driver(uri, auth=auth)
    try:
        with driver.session(database=database) as session:
            result = session.run(query)
            return [dict(record) for record in result]
    finally:
        driver.close()


def _neo4j_rows_http(base_url, auth, database, query):
    if requests is None:
        return None
    import urllib.parse

    payload = {"statements": [{"statement": query}]}
    paths = [f"/db/{database}/tx/commit", "/db/data/transaction/commit"]
    for path in paths:
        url = urllib.parse.urljoin(base_url, path)
        try:
            resp = requests.post(url, json=payload, auth=auth, timeout=30)
        except requests.RequestException:
            continue
        if resp.status_code // 100 != 2:
            continue
        try:
            body = resp.json()
        except ValueError:
            continue
        if body.get("errors"):
            continue
        try:
            cols = body["results"][0]["columns"]
            rows = [row["row"] for row in body["results"][0]["data"]]
        except (KeyError, IndexError, TypeError):
            continue
        return [dict(zip(cols, r)) for r in rows if isinstance(r, (list, tuple))]
    return None


def query_neo4j(uri, user, password, database, query):
    if user is None:
        raise RuntimeError("не задан пользователь Neo4j (-u / --user)")
    if password is None:
        raise RuntimeError("не задан пароль Neo4j (-p / --pass / NEO4J_PASSWORD)")
    try:
        return _neo4j_rows_driver(uri, (user, password), database, query)
    except Exception as drv_err:
        base = uri
        for scheme in ("https://", "http://"):
            if base.startswith(scheme):
                break
        else:
            host = base.split("://", 1)[-1].split("/")[0].rsplit(":", 1)[0]
            base = f"http://{host}:7474"
        rows = _neo4j_rows_http(base, (user, password), database, query)
        if rows is None:
            raise RuntimeError(
                f"Neo4j не ответил ни по Bolt ({uri}), ни по HTTP ({base}). "
                f"Ошибка драйвера: {drv_err}"
            ) from drv_err
        return rows


def rows_to_records(rows, obj_type):
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        name = ci_get(r, "name")
        if name is None:
            continue
        out.append({"Name": str(name), "Type": obj_type, "ObjectIdentifier": ci_get(r, "objectid"), "Properties": dict(r)})
    return out


def fetch_from_neo4j(uri, user, password, database, include_machines=False):
    sources = {}
    user_rows = query_neo4j(uri, user, password, database, USER_QUERY)
    sources[f"neo4j:{uri} (users)"] = rows_to_records(user_rows, "User")
    if include_machines:
        comp_rows = query_neo4j(uri, user, password, database, COMPUTER_QUERY)
        sources[f"neo4j:{uri} (computers)"] = rows_to_records(comp_rows, "Computer")
    return sources


# ---------------------------------------------------------------------------
# Вывод.
# ---------------------------------------------------------------------------

def fmt_flag(value, label):
    return label if value else ""


def render(accounts, show_asrep, show_kerb, names_only, active_only, include_machines=False):
    lines = []
    if names_only:
        shown = [a for a in accounts if (show_asrep and a["asrep"]) or (show_kerb and a["kerb"])]
        if not include_machines:
            shown = [a for a in shown if not a["is_machine"]]
        return "\n".join(a["name"] for a in shown) + ("\n" if shown else "")

    if show_asrep:
        asrep = [a for a in accounts if a["asrep"]]
        lines.append("=== AS-REP Roastable (не требуют предварительной аутентификации Kerberos) ===")
        if asrep:
            for a in asrep:
                flags = " ".join(filter(None, [
                    fmt_flag(a["enabled"] is False, "[disabled]"),
                    fmt_flag(a["lockedout"], "[locked]"),
                    fmt_flag(a["password_never_expires"], "[pwd never expires]"),
                    fmt_flag(a["is_machine"], "[machine]"),
                ]))
                extra = f"  {flags}" if flags else ""
                meta = "  ".join(filter(None, [
                    f"lastpwd:{a['last_pwd_set']}" if a["last_pwd_set"] else "",
                    f"sid:{a['objectid']}" if a["objectid"] else "",
                ]))
                meta_s = f"  ({meta})" if meta else ""
                lines.append(f"  {a['name']}{extra}{meta_s}")
        else:
            lines.append("  (не найдено)")
        lines.append("")

    if show_kerb:
        kerb = [a for a in accounts if a["kerb"] and (include_machines or not a["is_machine"])]
        lines.append("=== Kerberoastable (SPN у пользовательских учёток) ===")
        if kerb:
            for a in kerb:
                flags = " ".join(filter(None, [
                    fmt_flag(a["enabled"] is False, "[disabled]"),
                    fmt_flag(a["lockedout"], "[locked]"),
                    fmt_flag(a["password_never_expires"], "[pwd never expires]"),
                ]))
                extra = f"  {flags}".rstrip() if flags else ""
                spn_txt = ", ".join(a["spns"]) if a["spns"] else "(SPN в данных не перечислен)"
                lines.append(f"  {a['name']}{extra}")
                lines.append(f"    SPN: {spn_txt}")
        else:
            lines.append("  (не найдено)")
        lines.append("")

    lines.append(f"Всего объектов разобрано: {len(accounts)}; AS-REP: {sum(1 for a in accounts if a['asrep'])}; Kerberoastable: {sum(1 for a in accounts if a['kerb'])}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(
        description="Вывод учёток AS-REP / Kerberoastable из Neo4j (BloodHound LE/CE)."
    )
    ap.add_argument("-u", "--user", default=None, help="пользователь Neo4j (по умолчанию neo4j)")
    ap.add_argument("-p", "--pass", dest="password", default=None, help="пароль Neo4j (иначе NEO4J_PASSWORD из env, затем запрос)")
    ap.add_argument("--uri", default=None, help="Bolt URI (по умолчанию bolt://127.0.0.1:7687)")
    ap.add_argument("--db", default=None, help="имя БД Neo4j (по умолчанию neo4j)")
    ap.add_argument("--asrep", action="store_true", help="вывести только AS-REP Roastable")
    ap.add_argument("--kerberos", action="store_true", help="вывести только Kerberoastable (SPN)")
    ap.add_argument("--names-only", action="store_true", help="только имена учёток, по одному на строку")
    ap.add_argument("--active-only", action="store_true", help="только включённые (enabled) и не заблокированные учётки")
    ap.add_argument("--include-machines", action="store_true", help="не исключать машинные учётки (SPN у компьютеров)")
    ap.add_argument("--out", help="сохранить текст в файл (иначе stdout)")
    args = ap.parse_args()

    uri = args.uri or "bolt://127.0.0.1:7687"
    user = args.user or "neo4j"
    database = args.db or "neo4j"
    password = args.password or os.environ.get("NEO4J_PASSWORD")
    if not password:
        password = getpass.getpass("Neo4j password: ")

    show_asrep = bool(args.asrep)
    show_kerb = bool(args.kerberos)
    if not show_asrep and not show_kerb:
        show_asrep = show_kerb = True

    try:
        sources = fetch_from_neo4j(uri, user, password, database, args.include_machines)
    except Exception as e:
        print(f"[!] Neo4j: {e}", file=sys.stderr)
        return 2

    accounts = []
    seen = set()
    for path, recs in sources.items():
        for rec in recs:
            a = parse_account(rec)
            if a is None:
                continue
            key = (a["name"], a["objectid"])
            if key in seen:
                continue
            seen.add(key)
            accounts.append(a)

    if args.active_only:
        accounts = [a for a in accounts if a["enabled"] is not False and a["lockedout"] is not True]

    text = render(accounts, show_asrep, show_kerb, args.names_only, args.active_only, args.include_machines)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(text)
        print(f"[+] Сохранено: {args.out} (AS-REP: {sum(1 for a in accounts if a['asrep'])}, Kerberoastable: {sum(1 for a in accounts if a['kerb'])})")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())