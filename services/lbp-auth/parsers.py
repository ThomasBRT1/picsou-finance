"""La Banque Postale XHTML parsing.

The web space is server-rendered (`canalXHTML/*.ea`): there is no account JSON.
These parsers read the four pages the connector needs -- the login form, the
two synthesis pages and a statement page -- and fail with a typed
`FormatError` when the markup moved.
"""

import hashlib
import html as html_module
import re
import unicodedata
from datetime import datetime
from decimal import Decimal, InvalidOperation


class FormatError(Exception):
    """A page does not match the observed markup."""

    code = "UPSTREAM_FORMAT_CHANGED"


# The `span.pseudo-h3` product label, lower-cased and accent-insensitive enough
# for the labels the bank actually shows.
_PRODUCTS = {
    "livret a": "LIVRET_A",
    "livret d'epargne populaire": "LEP",
    "livret d'épargne populaire": "LEP",
    "lep": "LEP",
    "ldds": "LDDS",
    "livret de developpement durable": "LDDS",
    "livret de développement durable": "LDDS",
    "livret de developpement durable et solidaire": "LDDS",
    "livret de développement durable et solidaire": "LDDS",
    "compte sur livret": "CSL",
    "livret jeune": "LIVRET_JEUNE",
    "pel": "PEL",
    "plan d'epargne logement": "PEL",
    "plan d'épargne logement": "PEL",
    "cel": "CEL",
    "compte epargne logement": "CEL",
    "compte épargne logement": "CEL",
    "compte bancaire": "CURRENT_ACCOUNT",
}

_TAG = re.compile(r"<[^>]+>")
_SPACES = re.compile(r"\s+")


def text(fragment: str) -> str:
    """Visible text of an HTML fragment, entities decoded, whitespace collapsed."""
    return _SPACES.sub(" ", html_module.unescape(_TAG.sub(" ", fragment))).strip()


# The euro is the only currency this sidecar accepts. `_money` allow-lists it:
# the cell must carry an explicit `€` or whole-word `EUR` marker, and after
# those markers are stripped nothing letter-like or currency-like may remain.
# Anything else — a missing marker, an unknown token such as `KRW`/`ILS`/`XPF`
# next to a euro sign, or a foreign symbol — fails closed and never defaults
# to EUR.
_EUR_WORD = re.compile(r"\bEUR\b", re.IGNORECASE)


def _money(fragment: str, code: str = "UPSTREAM_FORMAT_CHANGED") -> tuple[Decimal, str]:
    """`(value, ISO currency)` of a French-formatted amount cell.

    The bank renders amounts like `+ 1 234,56 €` — narrow no-break spaces as
    thousand separators, comma decimals, the currency as a symbol or ISO code.
    Only EUR parses: a missing, unknown or foreign currency marker raises
    `FormatError` so it can never be silently stamped EUR.
    """
    raw = text(fragment)
    norm = (
        raw.replace("\u2212", "-")
        .replace("\u00a0", " ")
        .replace("\u202f", " ")
    )
    # A bare number never defaults to EUR: the cell must name the euro.
    if "€" not in norm and not _EUR_WORD.search(norm):
        raise FormatError(code)
    work = norm.replace("€", " ")
    work = _EUR_WORD.sub(" ", work)
    # Fail closed on anything left over that looks like a currency: any
    # remaining letter (an ISO code `_EUR_WORD` did not cover, e.g. `KRW`,
    # `ILS`, `XPF` next to a euro sign) or any remaining currency symbol
    # (Unicode `Sc`, e.g. `$`, `£`, `¥`) means the cell is not EUR-only.
    for char in work:
        if char.isalpha() or unicodedata.category(char) == "Sc":
            raise FormatError(code)
    work = work.replace(",", ".")
    work = re.sub(r"[^0-9.\-+]", "", work).replace("+", "")
    try:
        return Decimal(work), "EUR"
    except (InvalidOperation, ValueError) as exc:
        raise FormatError(code) from exc


def _decimal(fragment: str, code: str = "UPSTREAM_FORMAT_CHANGED") -> Decimal:
    """A machine-formatted decimal with no currency marker (the sr-only brut cell)."""
    raw = text(fragment)
    raw = (
        raw.replace("\u2212", "-")
        .replace("\u00a0", " ")
        .replace("\u202f", " ")
        .replace(",", ".")
    )
    raw = re.sub(r"[^0-9.\-+]", "", raw).replace("+", "")
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise FormatError(code) from exc


# ─── login form ──────────────────────────────────────────────────────────────


def parse_login_form(source: str) -> dict:
    """`{action, hidden, keys}` for the bank's login form.

    The keypad is ten text buttons in a per-load shuffled order. The bank's own
    script writes the *DOM position* of the clicked button into `password`, so
    the UI only ever sends positions back.
    """
    action = re.search(r'<form[^>]*action="([^"]+)"', source, re.I)
    if not action:
        raise FormatError()

    hidden: dict[str, str] = {}
    for tag in re.finditer(r"<input[^>]*type=\"hidden\"[^>]*>", source, re.I):
        name = re.search(r'name="([^"]*)"', tag.group(0), re.I)
        value = re.search(r'value="([^"]*)"', tag.group(0), re.I)
        if name:
            hidden[html_module.unescape(name.group(1))] = html_module.unescape(
                value.group(1) if value else ""
            )

    keypad = re.search(r'data-tb-cvd-id="password"(.*?)(?:</div>\s*</div>|$)', source, re.S | re.I)
    if not keypad:
        raise FormatError()
    keys = [
        html_module.unescape(label.strip())
        for label in re.findall(r"<button[^>]*type=\"button\"[^>]*>([^<]+)</button>", keypad.group(1), re.I)
    ][:10]
    if len(keys) != 10 or sorted(keys) != sorted("0123456789"):
        raise FormatError()

    return {"action": html_module.unescape(action.group(1)), "hidden": hidden, "keys": keys}


# ─── mobile-approval challenge ───────────────────────────────────────────────


def parse_polling(source: str) -> tuple[str | None, str | None]:
    """`(pph, URL_AF_POLLING)` of the "trusted device" page, or `(None, None)`."""
    pph = re.search(r'var\s+PPH\s*=\s*"([^"]+)"', source)
    polling = re.search(r'var\s+URL_AF_POLLING\s*=\s*"([^"]+)"', source)
    if not polling:
        return None, None
    return (pph.group(1) if pph else None), polling.group(1)


# ─── account cards ───────────────────────────────────────────────────────────


# The only observed account-list marker on a synthesis page: every card renders
# as `<div class="account-resume2020 ...">`. A page with zero such markers
# carries no account list at all (maintenance, error or partial page).
_SYNTHESIS_CONTAINER = re.compile(r"account-resume2020", re.I)

# No explicit "no accounts" empty state was observed on the real synthesis
# pages (unlike the statement pages, which say so — see `_EMPTY_OPERATIONS`).
# This pattern is therefore provisional: it only lets a page through as empty
# when the page both keeps its account-list container AND explicitly says
# there is nothing. In practice zero-card pages fail closed until such a
# marker is ever observed on the bank's pages.
_EMPTY_SYNTHESIS = re.compile(
    r"aucun(?:e|es)?\s+compte|pas de\s+compte|no accounts?",
    re.I,
)


# A member without a current account (CCP) still gets the "Vos comptes courants"
# synthesis page, but its body is an iframe of the bank's "sans_ccp" page instead
# of account cards. Observed 2026-12: the explicit "no current account" state.
_NO_CCP = re.compile(
    r'<iframe\b[^>]*?\bsrc="[^"]*/comptes_contrats/sans_ccp\.html(?:[?#][^"]*)?"', re.I
)


def page_shape(source: str) -> str:
    """Markup landmarks of a synthesis page, for a log line when it does not parse.

    Counts and CSS class names only: never text, amounts, links or identifiers.
    """
    classes: dict[str, int] = {}
    for attr in re.findall(r'\bclass="([^"]*)"', source, re.I):
        for token in attr.split():
            if re.search(r"account|compte|resume|card|produit|livret|epargne|synthese", token, re.I):
                classes[token] = classes.get(token, 0) + 1
    top = sorted(classes.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
    flags = {
        "bytes": len(source),
        "resume2020": len(re.findall(r"account-resume2020", source, re.I)),
        "statementLinks": len(re.findall(r"compte\.numero=", source, re.I)),
        "typeRecherche": len(re.findall(r"typeRecherche=", source, re.I)),
        "pseudoH3": len(re.findall(r'class="pseudo-h3"', source, re.I)),
        "amountEuro": len(re.findall(r'class="amount-euro"', source, re.I)),
        "emptyState": bool(_EMPTY_SYNTHESIS.search(text(source))),
        "loginForm": "formAccesCompte" in source,
        "angular": bool(re.search(r"<app-root|ng-version=", source, re.I)),
    }
    shape = " ".join(f"{k}={v}" for k, v in flags.items())

    def tally(items: list[str], limit: int) -> str:
        counts: dict[str, int] = {}
        for item in items:
            counts[item] = counts.get(item, 0) + 1
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
        return ",".join(f"{k}:{n}" for k, n in ranked)

    # Markup names only: custom elements, ids and class tokens are the page's own
    # vocabulary, not the member's data. Tokens with digits are dropped (they can
    # be per-account ids).
    def markup(names: list[str]) -> list[str]:
        return [n.lower() for n in names if not re.search(r"\d{3,}", n)]

    tags = markup(re.findall(r"<([a-z][a-z0-9]*-[a-z0-9-]+)\b", source, re.I))
    ids = markup(re.findall(r'\bid="([A-Za-z][\w-]{0,40})"', source))
    all_classes = markup(
        [t for a in re.findall(r'\bclass="([^"]*)"', source, re.I) for t in a.split()]
    )
    title = re.search(r"<title[^>]*>(.*?)</title>", source, re.S | re.I)
    title_text = re.sub(r"[^\w' -]", "", text(title.group(1)))[:60] if title else ""
    return (
        f"{shape} classes=" + ",".join(f"{k}:{n}" for k, n in top)
        + f" title={title_text!r} iframes={len(re.findall(r'<iframe', source, re.I))}"
        # Path only: a query string can carry a session token.
        + " iframeSrc="
        + ",".join(
            re.sub(r"\d{6,}", "#", html_module.unescape(src).split("?", 1)[0].split("#", 1)[0])[:160]
            for src in re.findall(r'<iframe\b[^>]*?\bsrc="([^"]*)"', source, re.I)
        )
        + " iframeParams="
        + ",".join(
            "&".join(sorted({p.split("=", 1)[0] for p in html_module.unescape(src).split("?", 1)[1].split("&")}))
            for src in re.findall(r'<iframe\b[^>]*?\bsrc="([^"?]*\?[^"]*)"', source, re.I)
        )
        + f" scripts={len(re.findall(r'<script', source, re.I))}"
        + f" tags={tally(tags, 20)} ids={tally(ids, 25)} topClasses={tally(all_classes, 30)}"
    )


def _card_label(block: str) -> str:
    product = re.search(r'class="pseudo-h3"[^>]*>(.*?)</span>', block, re.S | re.I)
    return text(product.group(1)) if product else ""


def _card_balance(block: str) -> tuple[Decimal, str]:
    balance = re.search(r'class="amount-euro"[^>]*>(.*?)</p>', block, re.S | re.I)
    if not balance:
        raise FormatError()
    # The cell prefixes the amount with a screen-reader label
    # (`<span class="lib sr-only">Solde </span>`); `_money` refuses any
    # leftover letters, so it only ever sees the amount itself.
    amount_html = re.sub(
        r'<span[^>]*\bsr-only\b[^>]*>.*?</span>',
        " ",
        balance.group(1),
        flags=re.S | re.I,
    )
    return _money(amount_html)


# The bank's life-insurance products, by their commercial name as the synthesis
# card shows it ("Vivaccio", observed 2026-12). They carry no statement link: the
# connector imports their value alone. Any other linkless product stays unsupported.
_LIFE_INSURANCE = re.compile(
    r"^(?:vivaccio|cachemire|excelium|easiovie|assurance[ -]vie)\b", re.I
)



def _contract_entry(block: str) -> str | None:
    link = re.search(r'href="([^"]*recupererPointEntree[^"]*)"', block, re.I)
    return html_module.unescape(link.group(1)) if link else None


# ─── life-insurance contract pages ───────────────────────────────────────────
#
# A contract card links into the bank's contract application ("NSI", observed
# 2026-12) through a chain of server redirects, small script-redirect pages, a
# framed routing page whose hidden form the browser submits on load, and finally
# the application at `/ws_nsi/nsi/consultation?identifiantContrat=…&codeProduit=…`.
# Its JSON API then gives the contract's breakdown by support category.

CONTRACT_APP_PATH = "/ws_nsi/nsi/consultation"

_SCRIPT_REDIRECT = re.compile(
    r"""location\.(?:replace|assign)\(\s*['"]([^'"]+\.ea(?:\?[^'"]*)?)['"]"""
    r"""|location(?:\.href)?\s*=\s*['"]([^'"]+\.ea(?:\?[^'"]*)?)['"]"""
    r"""|\bconst\s+urlRedirection\s*=\s*['"]([^'"]+\.ea(?:\?[^'"]*)?)['"]""",
    re.I,
)
_ROUTING_FORM = re.compile(r'<form\b([^>]*\bid="routageForm"[^>]*)>(.*?)</form>', re.S | re.I)
_FRAME = re.compile(r'<iframe\b[^>]*?\bsrc="([^"]+)"', re.I)
_LINK = re.compile(r'<a\b[^>]*\bhref="([^"]+\.ea(?:\?[^"]*)?)"', re.I)


def contract_next_hop(source: str) -> tuple[str, dict[str, str] | None] | None:
    """Where a page of the contract chain hands over: ``(target, form_or_None)``.

    In the browser's order of effect: the routing form submitted on load (its
    hidden fields, as is), then a script redirect, a frame, and the one link of
    a transition page. ``None`` when the page hands over nowhere.
    """
    routing = _ROUTING_FORM.search(source)
    if routing:
        action = re.search(r'\baction="([^"]+)"', routing.group(1), re.I)
        if not action:
            return None
        fields: dict[str, str] = {}
        for attrs in re.findall(r"<input\b([^>]*)>", routing.group(2), re.I):
            name = re.search(r'\bname="([^"]*)"', attrs, re.I)
            value = re.search(r'\bvalue="([^"]*)"', attrs, re.I)
            if name:
                fields[html_module.unescape(name.group(1))] = (
                    html_module.unescape(value.group(1)) if value else ""
                )
        return html_module.unescape(action.group(1)), fields
    redirect = _SCRIPT_REDIRECT.search(source)
    if redirect:
        return html_module.unescape(next(g for g in redirect.groups() if g)), None
    frame = _FRAME.search(source)
    if frame and not frame.group(1).startswith(("about:", "javascript:")):
        return html_module.unescape(frame.group(1)), None
    link = _LINK.search(source)
    if link and len(source) < 5000:
        return html_module.unescape(link.group(1)), None
    return None


_EURO_CATEGORY = re.compile(r"\beuros?\b", re.I)


def parse_euro_share(document: object) -> tuple[Decimal, Decimal]:
    """``(euro, total)`` of a contract's breakdown by support.

    ``document`` is the decoded ``…/valorisations/contrats/{id}/details/{code}``
    answer, numbers as ``Decimal`` (captured live 2026-12): compartments, then
    each formula (``rubriques``, "Formule Vivaccio Ambre"), then its asset
    classes (``classesActifs``, "Support(s) en Euros"), then their ``supports``
    with ``montant`` and ``deviseMontant``. Every support counts toward the
    total; those of a euro-fund class toward ``euro``. A support without its
    amount, in another currency, no support at all or a total that is not
    positive is a format change.
    """

    def items(container: object, key: str) -> list:
        value = container.get(key) if isinstance(container, dict) else None
        if not isinstance(value, list):
            raise FormatError()
        return value

    if not isinstance(document, dict):
        raise FormatError()
    euro = Decimal("0")
    total = Decimal("0")
    seen = 0
    for compartment in items(document, "detailsSupportContratAssuranceList"):
        for formula in items(compartment, "rubriques"):
            for asset_class in items(formula, "classesActifs"):
                label = asset_class.get("libelleClasseActif") if isinstance(asset_class, dict) else None
                if not isinstance(label, str):
                    raise FormatError()
                for support in items(asset_class, "supports"):
                    amount = support.get("montant") if isinstance(support, dict) else None
                    if (
                        not isinstance(amount, Decimal)
                        or support.get("deviseMontant") not in ("EUR", "€")
                        or amount < 0
                    ):
                        raise FormatError()
                    seen += 1
                    total += amount
                    if _EURO_CATEGORY.search(label):
                        euro += amount
    if not seen or total <= 0:
        raise FormatError()
    return euro, total


def class_labels(document: object) -> str:
    """The breakdown's asset-class labels (the bank's own product vocabulary, such
    as "Support(s) en Euros"), for a log line: never an amount."""
    names = []
    try:
        for compartment in document["detailsSupportContratAssuranceList"]:  # type: ignore[index]
            for formula in compartment["rubriques"]:
                for asset_class in formula.get("classesActifs") or []:
                    names.append(repr(str(asset_class.get("libelleClasseActif"))[:40]))
    except (KeyError, TypeError, AttributeError):
        pass
    return ",".join(names)[:600]


def json_shape(source: str, limit: int = 1500) -> str:
    """A JSON document as its structure, for a log line when it does not parse.

    Keys stay; a string becomes ``str``, a number ``num``; a list shows its
    length and its first item. Never a value.
    """
    import json

    try:
        document = json.loads(source)
    except ValueError:
        return f"not-json bytes={len(source)}"

    def shape(value: object, depth: int) -> str:
        if depth > 6:
            return "…"
        if isinstance(value, dict):
            return "{" + ",".join(f"{k}:{shape(v, depth + 1)}" for k, v in value.items()) + "}"
        if isinstance(value, list):
            return f"[{len(value)}x" + (shape(value[0], depth + 1) if value else "") + "]"
        if isinstance(value, bool):
            return "bool"
        if isinstance(value, (int, float)):
            return "num"
        return "null" if value is None else "str"

    return shape(document, 0)[:limit]


def parse_account_cards(source: str, unsupported: list[dict] | None = None) -> list[dict]:
    """Accounts shown on a synthesis page, with balance and statement coordinates.

    Fails closed on a cardless page -- a 200 maintenance/error/partial page must
    never read as an empty account list. ``[]`` is returned only when the page
    both keeps a recognised account-list container and explicitly says there
    are no accounts (mirroring how :func:`parse_transactions` treats a missing
    ``#mouvementsTable`` via ``_EMPTY_OPERATIONS``). No such empty-state marker
    was observed on the real synthesis pages, so in practice a zero-card page
    always raises ``FormatError`` (``UPSTREAM_FORMAT_CHANGED`` sidecar-side).
    """
    starts = [
        m.start()
        for m in re.finditer(
            r'<div\b[^>]*?\bclass="(?=[^"]*\baccount-resume2020\b)[^"]*"', source, re.I
        )
    ]
    accounts: list[dict] = []
    seen: set[str] = set()
    saw_linkless_card = False
    found_unsupported = False
    for index, start in enumerate(starts):
        end = starts[index + 1] if index + 1 < len(starts) else source.find("</li>", start)
        block = source[start:end if end >= 0 else len(source)]

        link = re.search(r'href="([^"]*compte\.numero=[^"]*)"', block, re.I)
        label = _card_label(block)
        if not link and _LIFE_INSURANCE.match(label):
            # Value only: a contract without its displayed number or balance is a
            # markup change, never an account to guess.
            number = re.search(r"N°\s*([0-9A-Za-z]+)", text(block))
            if not number:
                raise FormatError()
            stable_id = hashlib.sha1(number.group(1).encode("utf-8")).hexdigest()
            balance, currency = _card_balance(block)
            if stable_id not in seen:
                seen.add(stable_id)
                accounts.append(
                    {
                        "externalId": stable_id,
                        "statementId": None,
                        "kind": "LIFE_INSURANCE",
                        "name": label,
                        "balance": balance,
                        "currency": currency,
                        "typeRecherche": None,
                        # The card's own link into the contract pages, where the
                        # euro fund is read. Never logged: it names the contract.
                        "contractEntry": _contract_entry(block),
                    }
                )
            continue
        if not link and unsupported is not None and label and not _PRODUCTS.get(
            label.casefold().rstrip(" .")
        ):
            # A product this connector does not import (life insurance, for one)
            # has no statement link on the synthesis page. It is reported as
            # unsupported rather than failing the snapshot; a supported product
            # without its link still fails closed below.
            number = re.search(r"N°\s*([0-9A-Za-z]+)", text(block))
            key = number.group(1) if number else label
            stable_id = hashlib.sha1(key.encode("utf-8")).hexdigest()
            if stable_id not in seen:
                seen.add(stable_id)
                unsupported.append({"externalId": stable_id, "familyCode": label[:60]})
                found_unsupported = True
            continue
        if not link:
            # A recognised card block without its statement link must fail
            # closed: skipping it would read as a successful snapshot missing
            # that account and let the backend close it at zero (N1-family).
            # Flag it and fail after the loop so the explicit empty-state page
            # (container + "no accounts" message, no card content) still reads
            # as empty rather than as a broken card.
            saw_linkless_card = True
            continue
        href = html_module.unescape(link.group(1))
        number = re.search(r"compte\.numero=([0-9a-fA-F-]{36})", href)
        type_recherche = re.search(r"typeRecherche=(\d+)", href)
        if not number or not type_recherche:
            saw_linkless_card = True
            continue
        external_id = number.group(1)
        if external_id in seen:
            continue

        kind = _PRODUCTS.get(label.casefold().rstrip(" ."))
        if not kind:
            # Never skip a recognized account card: a supported account with an
            # unrecognized label must not be dropped from an otherwise "successful"
            # snapshot. Fail closed so the format change is diagnosed, not silent.
            raise FormatError()

        # `compte.numero` is a per-session UUID, not a stable account id: it
        # differs between two logins. The bank's displayed account number does
        # not, so the connector keys on a hash of it and keeps the UUID only for
        # the statement URL of this session.
        number = re.search(r"N°\s*([0-9A-Za-z]+)", text(block))
        if not number:
            raise FormatError()
        stable_id = hashlib.sha1(number.group(1).encode("utf-8")).hexdigest()

        balance, currency = _card_balance(block)
        if stable_id in seen:
            continue
        seen.add(stable_id)
        accounts.append(
            {
                "externalId": stable_id,
                "statementId": external_id,
                "kind": kind,
                "name": label or None,
                "balance": balance,
                "currency": currency,
                "typeRecherche": type_recherche.group(1),
            }
        )
    if accounts or found_unsupported:
        if saw_linkless_card:
            raise FormatError()
        return accounts
    # Zero parsed cards: only an explicit empty state on a page that still
    # shows its account-list container reads as "no accounts". Anything else
    # (maintenance text, error page, truncated page, stripped cards, a lone
    # card whose statement link is missing) fails closed so the backend never
    # closes real accounts at zero.
    if _SYNTHESIS_CONTAINER.search(source) and _EMPTY_SYNTHESIS.search(text(source)):
        return []
    # The bank's own "no current account" page, framed in a cardless synthesis
    # page: an explicit empty state, not a markup change.
    if not starts and _NO_CCP.search(source):
        return []
    raise FormatError()


# ─── operations table ────────────────────────────────────────────────────────


# A statement page with no operations carries no table; only an explicit message
# makes that an empty history rather than a changed page.
_EMPTY_OPERATIONS = re.compile(
    r"aucun(?:e|es)?\s+(?:op[ée]ration|mouvement)|pas d['’]op[ée]ration|no operations?",
    re.I,
)


def parse_transactions(source: str) -> list[dict]:
    """Rows of `#mouvementsTable`, or an empty list on an explicit no-operations page."""
    table = re.search(r'<table[^>]*id="mouvementsTable".*?</table>', source, re.S | re.I)
    if not table:
        # Returning [] for any 200 would mark a changed statement page as a complete
        # empty history; fail closed unless the page explicitly says there is nothing.
        if _EMPTY_OPERATIONS.search(text(source)):
            return []
        raise FormatError()
    rows = re.findall(r'<tr class="row btn-full-lightbox".*?</tr>', table.group(0), re.S | re.I)
    transactions: list[dict] = []
    occurrences: dict[tuple[str, str, str], int] = {}
    for row in rows:
        date_part = re.search(r'class="sorted-value"[^>]*>([^<]+)<', row, re.I)
        label_part = re.search(r'class="col label col-libelle"[^>]*>(.*?)</td>', row, re.S | re.I)
        amount_part = re.search(r'class="col label col-montant-brut[^"]*"[^>]*>(.*?)</td>', row, re.S | re.I)
        visible_part = re.search(
            r'<td[^>]*class="[^"]*\bcol-montant\b(?!-)[^"]*"[^>]*>(.*?)</td>', row, re.S | re.I
        )
        if not date_part or not label_part or not amount_part or not visible_part:
            raise FormatError()
        try:
            when = datetime.strptime(date_part.group(1).strip(), "%d/%m/%Y").date()
        except ValueError as exc:
            raise FormatError() from exc
        label = text(label_part.group(1)) or "La Banque Postale operation"
        # The value comes from the machine-formatted brut cell; the currency must
        # come from the visible cell, which is the only one that carries it.
        # A missing or non-EUR currency fails closed in `_money`.
        amount = _decimal(amount_part.group(1))
        _, currency = _money(visible_part.group(1))
        # The rows carry no bank id. A deterministic hash over the visible fields
        # plus an occurrence counter among identical rows keeps re-syncs idempotent
        # when a new operation is prepended: the page index is not part of the key,
        # so every existing row keeps its id.
        key = (when.isoformat(), label, str(amount))
        occurrence = occurrences.get(key, 0)
        occurrences[key] = occurrence + 1
        external_id = hashlib.sha1(
            f"{key[0]}|{key[1]}|{key[2]}|{occurrence}".encode("utf-8")
        ).hexdigest()
        transactions.append(
            {
                "externalId": external_id,
                "date": when.isoformat(),
                "dueDate": None,
                "amount": str(amount),
                "currency": currency,
                "label": label,
                "typeCode": None,
            }
        )
    return transactions
