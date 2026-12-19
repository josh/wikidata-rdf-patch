import http.cookiejar
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Literal, TypedDict

from wikidata_rdf_patch.wikidata_typing import (
    Descriptions,
    Entity,
    Labels,
    Statement,
)

logger = logging.getLogger("mediawiki-api")

DEFAULT_USER_AGENT = (
    "wikidata-rdf-patch/1.0 (https://github.com/josh/wikidata-rdf-patch)"
)

DEFAULT_MAXLAG: int = 5
DEFAULT_RETRIES: int = 15
DEFAULT_RETRY_AFTER: float = 30.0

_MAX_RETRY_AFTER: float = 300.0
_TIMEOUT: float = 60.0


class Error(Exception):
    code: str
    info: str
    lag: float | None
    retry_after: float | None

    def __init__(
        self,
        code: str,
        info: str,
        lag: float | None = None,
        retry_after: float | None = None,
    ):
        self.code = code
        self.info = info
        self.lag = lag
        self.retry_after = retry_after
        super().__init__(f"[{code}] {info}")


def _retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


class RetriesExhaustedError(Exception):
    pass


def _sleep_for_retry(error: Exception, retry_after: float, deadline: float) -> bool:
    server_retry_after: float | None = None
    if isinstance(error, urllib.error.HTTPError):
        if error.code not in (429, 503):
            return False
        server_retry_after = _retry_after_seconds(error.headers.get("Retry-After"))
    elif isinstance(error, Error):
        if error.code != "maxlag":
            return False
        server_retry_after = error.retry_after
    else:
        return False

    # Retry-After is a minimum; MediaWiki always sends 5 for maxlag.
    wait = min(max(retry_after, server_retry_after or 0.0), _MAX_RETRY_AFTER)
    if time.monotonic() + wait > deadline:
        raise RetriesExhaustedError("deadline reached") from error
    logger.warning("%s; waiting %.1f seconds", error, wait)
    time.sleep(wait)
    return True


# https://www.wikidata.org/w/api.php?action=help
def _request(
    action: str,
    method: Literal["GET", "POST"],
    params: dict[str, str],
    cookies: http.cookiejar.CookieJar,
    user_agent: str,
    maxlag: int | None = None,
) -> dict[str, Any]:
    logger.debug("mediawiki-api: %s", action)
    url = "https://www.wikidata.org/w/api.php"
    headers: dict[str, str] = {
        "User-Agent": user_agent,
    }
    params["action"] = action
    params["format"] = "json"
    if maxlag is not None:
        params["maxlag"] = str(maxlag)
    encoded_params = urllib.parse.urlencode(params)
    post_data: bytes | None = None
    if method == "GET":
        url = f"{url}?{encoded_params}"
    elif method == "POST":
        post_data = encoded_params.encode("utf-8")
    req = urllib.request.Request(url, data=post_data, headers=headers, method=method)
    cookies.add_cookie_header(req)
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as response:
        data = response.read()
        assert isinstance(data, bytes)
        cookies.extract_cookies(response, req)
        retry_after = _retry_after_seconds(response.headers.get("Retry-After"))
    api_data: dict[str, Any] = json.loads(data)

    if api_error := api_data.get("error"):
        if api_data["error"].get("info"):
            logger.error("[%s] %s", action, api_data["error"]["info"])
        for message in api_data["error"].get("messages", []):
            logger.error("[%s] %s", action, message["name"])
        raise Error(
            code=api_error["code"],
            info=api_error["info"],
            lag=api_error.get("lag"),
            retry_after=retry_after,
        )

    warnings = api_data.get("warnings", {}).get(action, {})
    for warning in warnings.values():
        logger.warning("[%s] %s", action, warning)

    return api_data


def _get(
    action: str,
    params: dict[str, str],
    user_agent: str,
    deadline: float = float("inf"),
) -> dict[str, Any]:
    retries = DEFAULT_RETRIES
    retry_after = DEFAULT_RETRY_AFTER
    while True:
        try:
            retries -= 1
            return _request(
                method="GET",
                action=action,
                params=params,
                cookies=http.cookiejar.CookieJar(),
                user_agent=user_agent,
            )
        except urllib.error.HTTPError as e:
            if retries > 0 and _sleep_for_retry(e, retry_after, deadline):
                retry_after *= 2
                continue
            raise


# https://www.wikidata.org/w/api.php?action=help&modules=query%2Btokens
def _token(
    type: Literal["login", "csrf"],
    cookies: http.cookiejar.CookieJar,
    user_agent: str,
) -> str:
    params = {"meta": "tokens", "type": type}
    resp = _request(
        method="GET",
        action="query",
        params=params,
        cookies=cookies,
        user_agent=user_agent,
    )
    token = resp["query"]["tokens"][f"{type}token"]
    assert isinstance(token, str)
    return token


@dataclass
class Session:
    cookies: http.cookiejar.CookieJar
    user_agent: str
    maxlag: int
    csrf_token: str
    login_token: str
    username: str
    password: str


class LoginError(Exception):
    pass


# https://www.wikidata.org/w/api.php?action=help&modules=login
def _login(session: Session) -> None:
    session.login_token = _token(
        type="login",
        cookies=session.cookies,
        user_agent=session.user_agent,
    )
    params = {
        "lgname": session.username,
        "lgpassword": session.password,
        "lgtoken": session.login_token,
    }
    resp = _request(
        method="POST",
        action="login",
        params=params,
        cookies=session.cookies,
        user_agent=session.user_agent,
        maxlag=session.maxlag,
    )
    result: str = resp["login"]["result"]
    if result == "Success":
        session.csrf_token = _token(
            type="csrf",
            cookies=session.cookies,
            user_agent=session.user_agent,
        )
    else:
        raise LoginError(resp["login"]["reason"])


def _login_with_retries(
    session: Session,
    retries: int,
    retry_after: float,
    deadline: float,
) -> None:
    while retries > 0:
        try:
            retries -= 1
            _login(session=session)
            return
        except urllib.error.HTTPError as e:
            if retries > 0 and _sleep_for_retry(e, retry_after, deadline):
                retry_after *= 2
                continue
            raise
        # https://www.mediawiki.org/wiki/Manual:Maxlag_parameter
        except Error as e:
            if retries > 0 and _sleep_for_retry(e, retry_after, deadline):
                retry_after *= 2
                continue
            if retries == 0 and e.code == "maxlag":
                raise RetriesExhaustedError("out of retries") from e
            raise

    raise RetriesExhaustedError("out of retries")


# https://www.wikidata.org/w/api.php?action=help&modules=login
def login(
    username: str,
    password: str,
    user_agent: str = DEFAULT_USER_AGENT,
    maxlag: int = DEFAULT_MAXLAG,
    retries: int = DEFAULT_RETRIES,
    retry_after: float = DEFAULT_RETRY_AFTER,
    deadline: float = float("inf"),
) -> Session:
    session = Session(
        cookies=http.cookiejar.CookieJar(),
        csrf_token="",
        login_token="",
        username=username,
        password=password,
        user_agent=user_agent,
        maxlag=maxlag,
    )
    _login_with_retries(
        session=session,
        retries=retries,
        retry_after=retry_after,
        deadline=deadline,
    )
    return session


# https://www.wikidata.org/w/api.php?action=help&modules=logout
def logout(session: Session) -> None:
    params = {"token": session.csrf_token}
    _request(
        method="POST",
        action="logout",
        params=params,
        cookies=session.cookies,
        user_agent=session.user_agent,
    )


def wbgetentities(
    ids: list[str],
    user_agent: str,
    deadline: float = float("inf"),
) -> dict[str, Entity]:
    assert len(ids) > 0, "must specify at least one ID"
    assert len(ids) <= 50, "must specify at most 50 IDs"
    resp = _get(
        action="wbgetentities",
        params={"ids": "|".join(ids)},
        user_agent=user_agent,
        deadline=deadline,
    )
    assert resp.get("success") == 1, "wbgetentities failed"
    entities: dict[str, Entity] = resp["entities"]
    return entities


# https://www.wikidata.org/w/api.php?action=help&modules=query%2Bsearch
def search_items(
    query: str,
    user_agent: str,
    deadline: float = float("inf"),
) -> list[str]:
    resp = _get(
        action="query",
        params={"list": "search", "srsearch": query, "srnamespace": "0"},
        user_agent=user_agent,
        deadline=deadline,
    )
    if warnings := resp.get("warnings", {}).get("search"):
        raise Error(code="search-warning", info=f"{query}: {warnings}")
    return [result["title"] for result in resp["query"]["search"]]


class WikibaseEditEntityData(TypedDict, total=False):
    labels: Labels
    descriptions: Descriptions
    claims: list[Statement]


# https://www.wikidata.org/w/api.php?action=help&modules=wbeditentity
def wbeditentity(
    session: Session,
    qid: str | None,
    edit_data: WikibaseEditEntityData,
    baserevid: int | None = None,
    summary: str | None = None,
    retries: int = DEFAULT_RETRIES,
    retry_after: float = DEFAULT_RETRY_AFTER,
    deadline: float = float("inf"),
) -> str:
    assert qid is None or qid.startswith("Q"), "QID must start with Q"

    while retries > 0:
        try:
            params = {
                "token": session.csrf_token,
                "bot": "1",
                "assert": "bot",
                "data": json.dumps(edit_data),
            }
            if qid is None:
                params["new"] = "item"
            else:
                params["id"] = qid
            if baserevid:
                params["baserevid"] = str(baserevid)
            if summary:
                params["summary"] = summary

            retries -= 1
            resp = _request(
                method="POST",
                action="wbeditentity",
                params=params,
                cookies=session.cookies,
                user_agent=session.user_agent,
                maxlag=session.maxlag,
            )

            success: int = resp.get("success", 0)
            if success == 1:
                return qid or resp["entity"]["id"]
            assert qid, "wbeditentity failed"
            continue

        except urllib.error.HTTPError as e:
            # May already be created
            if qid is None and e.code == 503:
                raise
            if retries > 0 and _sleep_for_retry(e, retry_after, deadline):
                retry_after *= 2
                continue
            raise
        # https://www.mediawiki.org/wiki/Manual:Maxlag_parameter
        except Error as e:
            if e.code == "assertbotfailed" and retries > 0:
                logger.warning("session expired, logging in again")
                _login_with_retries(
                    session=session,
                    retries=retries,
                    retry_after=retry_after,
                    deadline=deadline,
                )
                continue
            if retries > 0 and _sleep_for_retry(e, retry_after, deadline):
                retry_after *= 2
                continue
            if retries == 0 and e.code == "maxlag":
                raise RetriesExhaustedError("out of retries") from e
            raise

    raise RetriesExhaustedError("out of retries")


def fetch_page_qids(
    title: str,
    user_agent: str,
    deadline: float = float("inf"),
) -> set[str]:
    if not title:
        return set()

    params = {
        "titles": title,
        "prop": "extracts",
        "explaintext": "1",
    }

    data = _get(
        action="query",
        params=params,
        user_agent=user_agent,
        deadline=deadline,
    )

    pages = data["query"]["pages"]
    assert len(pages) == 1, "Expected one page"
    page = next(iter(pages.values()))
    text = page["extract"]
    return set(re.findall(r"Q[0-9]+", text))
