"""nvm's download mirror: which one this Mac names, and what that mirror's index offers.

`NVM_NODEJS_ORG_MIRROR` is nvm's own variable, and the setting here is that variable, named after
it: the `NvmNodejsOrgMirror` preference when set (a managed layer outranking a user one, as for
every preference), else the variable as the operator's login shell exports it, else none. nvm
persists no mirror on disk, and a launchd agent has no terminal environment, so those two are the
only places this Mac can say where `nvm install` downloads from.

A mirror URL commonly includes a read token (`https://token:<secret>@host/...`). The setting
keeps the URL with no credential, `NvmNodejsOrgMirrorCredential` says one is stored, and the
credential itself is a generic password in the login keychain that Settings writes. The daemon
never runs `security`: it asks the signed `downtimer-inventory` helper, which the item's access
list names, for that one item (`read_keychain_credential`). The raw value lives in memory only;
the handed-over command carries `CREDENTIAL_PLACEHOLDER` where the credential goes, and the app
fills it from the keychain at *Copy Command* time. Every name, detail, log line, cache and
artifact gets `redact`'s form, and curl reads the URL from its standard input, so the token is
not in any process's argv either.

The mirror's offer is read from `index.tab`, the file nvm itself reads to decide what exists
(`nvm_ls_remote_index_tab` downloads `$MIRROR/index.tab`; `nvm install` resolves its version
from that list). `index.json` is never read: the two can disagree on one mirror - a proxy
caching each separately - and nvm downloads `index.tab` with `--fail`, so a mirror without one
gives nvm nothing to resolve a version from, and no figure read elsewhere can back a command.
"""

import hashlib
import json
import os
import platform
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple, TypedDict

import artifacts
import dtcommon

VARIABLE = "NVM_NODEJS_ORG_MIRROR"
# Where a mirror came from, recorded on the tool's manager record; "" is none.
SOURCE_PREFERENCE = "preference"
SOURCE_LOGIN_SHELL = "login-shell"
# The tool's `upstream_source` when the mirror's index supplied the figure.
UPSTREAM_SOURCE = "mirror-index"
INDEX_TAB = "index.tab"
# How a row and the Settings window name the file the figure came from.
INDEX_WORDS = "the mirror's index.tab, which nvm reads"
HTTP_OK = 200
HTTP_NOT_FOUND = 404
# A mirror answering 404 for index.tab: not retried, because it is an answer.
NO_INDEX_TAB = (
    "the mirror has no index.tab, the file nvm reads, so `nvm install <version>` cannot resolve "
    "a version from it"
)
# The index.tab columns read here and by nvm, by name at nvm's 1-based awk position: nvm drops
# the header unread (`sed 1d`) and reads `$1` and `$10`, so the header is checked to contain the
# names at those positions before any row is trusted.
TAB_COLUMNS = {1: "version", 3: "files", 10: "lts"}
CACHE_FILENAME = "nvm-mirror-index.json"
# An entry under an earlier schema may be an index.json answer, which nvm does not read (2), or
# an answer to a request nvm does not make, with its slash normalized and no `--compressed` (3).
CACHE_SCHEMA = 4
CURL = "/usr/bin/curl"
CURL_MAX_TIME_SECONDS = 30
FETCH_TIMEOUT_SECONDS = 45
REDACTED = "***"
CURL_FAILURE_PREFIX = "curl exit "
HTTP_FAILURE_PREFIX = "HTTP "
# curl writes the final response's status, after any redirect, on a line after the body.
WRITE_OUT_STATUS = "\n%{http_code}"
# The `files` entry naming the macOS tarball nvm downloads, per `platform.machine()`.
TARBALL_KEYS = {"arm64": "osx-arm64-tar", "x86_64": "osx-x64-tar"}
# nvm's `nvm_get_download_slug` fetches the x64 tarball on Apple silicon below 14.17.0 and on
# 15.x, where Node published no darwin-arm64 build.
ARM64_FIRST_BUILDS = (("14.17.0", "15.0.0"), ("16.0.0", ""))
# Characters nvm itself refuses in a mirror, plus whitespace and the double quote, which would
# end curl's quoted `url = "..."` line early.
REFUSED_CHARACTERS = "`\\'\"() \t\n\r"
# Where the credential goes in a handed-over command. The app replaces it with the keychain's
# credential when the command is copied and with `MASK` when it is shown; a file downtimer writes
# only ever holds this. Angle brackets, so `shell_argument` always quotes the whole URL and the
# filled value stays inside single quotes.
CREDENTIAL_PLACEHOLDER = "<downtimer-keychain-credential>"
MASK = "•••"
# The keychain item Settings writes and the inventory helper reads: a generic password.
KEYCHAIN_SERVICE = "com.github.arubdesu.downtimer.nvm-mirror"
KEYCHAIN_ACCOUNT = "NvmNodejsOrgMirror"
# The helper's argument, and its exit statuses: 0 prints the credential, these say why not.
HELPER_ARGUMENT = "--nvm-mirror-credential"
HELPER_NO_ITEM = 3
HELPER_UNREADABLE = 4
HELPER_TIMEOUT_SECONDS = 15
PLAINTEXT_REFUSAL = (
    "the NvmNodejsOrgMirror setting holds a credential in plain text; enter the mirror again in "
    "Settings → Dependencies → nvm download mirror, which keeps the credential in the login "
    "keychain, and delete the old value"
)

Runner = Callable[..., Tuple[int, str, str]]


class IndexRead(TypedDict):
    """What one mirror's index offers this architecture, or why it could not be read."""

    # Release line (Node's major) -> the newest version the index lists with the tarball.
    newest_by_line: Dict[str, str]
    # The newest of those across every line, "" when there is none.
    newest: str
    tarball: str
    error: str
    # "fetched", "cache" or "" when nothing was read.
    served: str
    fetched_utc: str


# One release as index.tab lists it: (version without its "v", the `files` it names).
Release = Tuple[str, List[str]]


def redact(url: str) -> str:
    """The URL with any user, password and query replaced by `REDACTED`, else unchanged."""
    if not url:
        return ""
    parts = urllib.parse.urlsplit(url)
    netloc = parts.netloc
    if "@" in netloc:
        netloc = REDACTED + "@" + netloc.rpartition("@")[2]
    query = REDACTED if parts.query else ""
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, query, ""))


def split_credential(url: str) -> Tuple[str, str]:
    """(the URL with no user or password, "user:password" or "") - the two halves Settings
    stores apart: the first in the preference, the second in the keychain."""
    if not url:
        return "", ""
    parts = urllib.parse.urlsplit(url)
    if "@" not in parts.netloc:
        return url, ""
    credential, _, host = parts.netloc.rpartition("@")
    return urllib.parse.urlunsplit((parts.scheme, host) + tuple(parts[2:])), credential


def with_credential(url: str, credential: str) -> str:
    """`url` with `credential` as its user and password, or `url` unchanged when it is ""."""
    if not url or not credential:
        return url
    parts = urllib.parse.urlsplit(url)
    return urllib.parse.urlunsplit(
        (parts.scheme, credential + "@" + parts.netloc) + tuple(parts[2:])
    )


def read_keychain_credential(helper: str, runner: Runner = dtcommon.run) -> Tuple[str, str]:
    """(the stored credential, "") or ("", why), from the inventory helper.

    The helper reads the one generic password with the keychain's user interface turned off, so
    an access list that does not name it fails instead of raising a prompt from a background
    run. The credential comes back on its standard output, never in an argument or a log line.
    """
    if not helper:
        return "", "the downtimer-inventory helper, which reads the keychain item, is not there"
    code, stdout, stderr = runner([helper, HELPER_ARGUMENT], HELPER_TIMEOUT_SECONDS)
    if code == HELPER_NO_ITEM:
        return "", "the login keychain has no nvm mirror credential"
    if code != 0:
        return "", "the login keychain's nvm mirror credential could not be read: {}".format(
            stderr.strip()[:160] or "exit {}".format(code)
        )
    credential = stdout.rstrip("\n")
    if not credential:
        return "", "the login keychain's nvm mirror credential is empty"
    return credential, ""


def scrub(text: str, mirror: str) -> str:
    """`text` with the raw mirror, and its user and password, replaced by their redaction."""
    if not mirror:
        return text
    scrubbed = text.replace(mirror, redact(mirror))
    parts = urllib.parse.urlsplit(mirror)
    # Longest first, so a password that contains the user name is not half-replaced.
    for secret in sorted(
        {value for value in (parts.password, parts.username, parts.query) if value},
        key=len,
        reverse=True,
    ):
        scrubbed = scrubbed.replace(secret, REDACTED)
    return scrubbed


def refusal(url: str) -> str:
    """Why `url` cannot be a mirror, or "" when it can be fetched."""
    if not url:
        return "the mirror is empty"
    if any(character in url for character in REFUSED_CHARACTERS):
        return "a mirror may only be a URL: no spaces, quotes, backslashes or parentheses"
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        return "a mirror is an http or https URL with a host, as nvm reads it"
    if parts.query or parts.fragment:
        # nvm appends `/index.tab` to the whole value, so it would land inside the query.
        return "a mirror has no query or fragment: nvm adds /index.tab to the end of the URL"
    return ""


def index_url(mirror: str) -> str:
    """`<mirror>/index.tab` exactly as nvm builds it, so a mirror ending in a slash gets two.

    Not normalized, because a proxy can cache `…//index.tab` as its own object: measured
    2026-12-09, an organization's mirror served nvm's double-slash, gzip-encoded request a
    215411-byte index without the newest release while every other form got nodejs.org's
    216282 bytes with it, so a cleaned-up URL told the operator to install a version nvm
    reported as not found.
    """
    return mirror + "/" + INDEX_TAB


def tarball_key(machine: str = "") -> str:
    """The `files` entry for this Mac's architecture, "" for one nvm publishes no tarball for."""
    return TARBALL_KEYS.get(machine or platform.machine(), "")


def fetch_index(mirror: str, runner: Runner = dtcommon.run) -> Tuple[List[Release], str]:
    """(the releases `<mirror>/index.tab` lists, "") or ([], why), one curl, redirects followed.

    curl rather than urllib, as every other fetch here, so the system proxy and trust store apply.
    The URL goes in on standard input as a config line (`-K -`), never in argv, where any
    process listing would show its token. No `-f`: the final status is read instead, so a 404 -
    a mirror with no index.tab - is told apart from a failure to reach one. `-L` without
    `--location-trusted`, so curl does not send the URL's credentials on to a redirect's other
    host, which is where a signed CDN URL answers. The URL and `--compressed` are nvm's request
    as `nvm_download` makes it, because the proxy answered a cleaned-up one differently.
    """
    url = redact(index_url(mirror))
    quoted = index_url(mirror).replace("\\", "\\\\").replace('"', '\\"')
    code, stdout, stderr = runner(
        [
            CURL,
            # First, so `~/.curlrc` is not read: nvm_download's own `curl -q`. The URL's
            # credentials come in on `-K -`, which `-q` does not stop.
            "-q",
            "-sL",
            # nvm_download sends this whenever curl supports it; the encoding is part of what a
            # caching proxy keys on, so the request is nvm's own.
            "--compressed",
            "--max-time",
            str(CURL_MAX_TIME_SECONDS),
            "--write-out",
            WRITE_OUT_STATUS,
            "-K",
            "-",
        ],
        timeout=FETCH_TIMEOUT_SECONDS,
        stdin_text='url = "{}"\n'.format(quoted),
    )
    if code != 0:
        detail = ": " + stderr.strip()[:160] if stderr.strip() else ""
        return [], scrub("{}{} for {}{}".format(CURL_FAILURE_PREFIX, code, url, detail), mirror)
    body, _, status = stdout.rpartition("\n")
    if not status.strip().isdigit():
        return [], "curl wrote no HTTP status for {}".format(url)
    if int(status) == HTTP_NOT_FOUND:
        return [], "{} (404 for {})".format(NO_INDEX_TAB, url)
    if int(status) != HTTP_OK:
        return [], "{}{} for {}".format(HTTP_FAILURE_PREFIX, status, url)
    releases, why = parse_tab(body)
    return releases, "{} is not nvm's index.tab format: {}".format(url, why) if why else ""


def parse_tab(text: str) -> Tuple[List[Release], str]:
    """nodejs.org's index.tab as nvm reads it: the header line, then a row per release whose
    whitespace-split fields are positional - awk's default, which is how nvm splits them."""
    lines = text.splitlines()
    header = lines[0].split() if lines else []
    for position, name in TAB_COLUMNS.items():
        if len(header) < position or header[position - 1] != name:
            return [], "its header has no {!r} in column {}".format(name, position)
    releases: List[Release] = []
    for line in lines[1:]:
        fields = line.split()
        # nvm skips a row with no first field; one without a files field names no tarball.
        if len(fields) < 3:
            continue
        releases.append((fields[0].lstrip("v"), fields[2].split(",")))
    if not releases:
        return [], "it lists no release under its header"
    return releases, ""


def tarball_for(version: str, tarball: str) -> str:
    """The `files` entry nvm's download of `version` needs, given this Mac's `tarball`."""
    if tarball != TARBALL_KEYS["arm64"]:
        return tarball
    for first, until in ARM64_FIRST_BUILDS:
        if not dtcommon.version_is_below(version, first) and (
            not until or dtcommon.version_is_below(version, until)
        ):
            return tarball
    return TARBALL_KEYS["x86_64"]


def newest_by_line(releases: List[Release], tarball: str) -> Tuple[Dict[str, str], str]:
    """({line: newest version with the tarball}, "") from index.tab's releases, or ({}, why).

    The index is newest-first, but nothing here depends on that: each line keeps its highest
    version by `dtcommon.version_is_below`. nvm itself does not read `files`; it derives the
    tarball's name and downloads it, so a release whose `files` do not name that tarball is one
    whose `nvm install` would fail here, and is not a figure.
    """
    found: Dict[str, str] = {}
    for version, files in releases:
        if not version or tarball_for(version, tarball) not in files:
            continue
        line = version.split(".")[0]
        if line not in found or dtcommon.version_is_below(found[line], version):
            found[line] = version
    if not found:
        return {}, "the index lists no release with {}".format(tarball)
    return found, ""


def newest_of(by_line: Dict[str, str]) -> str:
    newest = ""
    for version in by_line.values():
        if not newest or dtcommon.version_is_below(newest, version):
            newest = version
    return newest


def cache_key(mirror: str, tarball: str) -> str:
    """A digest of the raw mirror and the tarball: a new token or URL is a new cache entry, and
    the file records no part of the URL that is not redacted."""
    return hashlib.sha256((mirror + "\n" + tarball).encode("utf-8", "replace")).hexdigest()


def read_index(
    mirror: str,
    support_dir: str,
    window_seconds: int,
    retry_policy: Dict[str, Any],
    runner: Runner = dtcommon.run,
    machine: str = "",
) -> IndexRead:
    """The mirror's offer, from the cache inside `window_seconds` and from the mirror past it.

    Only a successful read is cached, with the time it was fetched, as the CLI upstream cache
    does: a cached failure would look like an answer. A failure is retried by `retry_policy`
    and then reported, with no fall back to nodejs.org, whose newest is not what this mirror
    offers.
    """
    tarball = tarball_key(machine)
    result: IndexRead = {
        "newest_by_line": {},
        "newest": "",
        "tarball": tarball,
        "error": "",
        "served": "",
        "fetched_utc": "",
    }
    if not tarball:
        result["error"] = "nvm publishes no macOS tarball for {}".format(
            machine or platform.machine()
        )
        return result
    key = cache_key(mirror, tarball)
    path = os.path.join(support_dir, CACHE_FILENAME) if support_dir else ""
    stored = read_cache(path)
    remembered = stored.get(key) or {}
    fetched = remembered.get("fetched_epoch")
    if isinstance(fetched, int) and time.time() - fetched <= window_seconds:
        # A dict comprehension reading the cached lines back as strings.
        cached = {str(line): str(version) for line, version in remembered["newest_by_line"].items()}
        result["newest_by_line"] = cached
        result["newest"] = newest_of(cached)
        result["served"] = "cache"
        result["fetched_utc"] = str(remembered.get("fetched_utc", ""))
        return result

    def attempt() -> Tuple[Optional[Dict[str, str]], Optional[str]]:
        releases, error = fetch_index(mirror, runner)
        if error:
            return None, error
        by_line, why = newest_by_line(releases, tarball)
        return (by_line, None) if by_line else (None, "{}: {}".format(redact(mirror), why))

    # Only a failed transfer or an HTTP error is asked again: a 404, an index that parsed and
    # lists nothing for this Mac, or one that did not parse says the same on every attempt.
    answered, error = dtcommon.retry_with_backoff(
        "nvm-mirror-index",
        attempt,
        retry_policy,
        stop_on=lambda failure: not failure.startswith((CURL_FAILURE_PREFIX, HTTP_FAILURE_PREFIX)),
    )
    if error or answered is None:
        result["error"] = scrub(error or "no answer", mirror)
        return result
    stamp = dtcommon.utc_stamp()
    result["newest_by_line"] = answered
    result["newest"] = newest_of(answered)
    result["served"] = "fetched"
    result["fetched_utc"] = stamp
    if path:
        stored[key] = {
            "mirror": redact(mirror),
            "tarball": tarball,
            "newest_by_line": answered,
            "fetched_epoch": int(time.time()),
            "fetched_utc": stamp,
        }
        write_error = artifacts.write_json_atomically(
            path, {"schema": CACHE_SCHEMA, "mirrors": stored}
        )
        if write_error:
            # The next run asks again. Wasteful, never wrong.
            dtcommon.log("nvm mirror index cache not written: " + scrub(write_error, mirror))
    return result


def read_cache(path: str) -> Dict[str, Dict[str, Any]]:
    """The cache's entries by key, {} when absent, unreadable or another schema."""
    if not path:
        return {}
    try:
        with open(path) as handle:
            loaded = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict) or loaded.get("schema") != CACHE_SCHEMA:
        return {}
    mirrors = loaded.get("mirrors")
    if not isinstance(mirrors, dict):
        return {}
    # A dict comprehension keeping only entries with the shape a cache hit reads.
    return {
        str(key): entry
        for key, entry in mirrors.items()
        if isinstance(entry, dict) and isinstance(entry.get("newest_by_line"), dict)
    }


def verify(mirror: str, runner: Runner = dtcommon.run, machine: str = "") -> Tuple[bool, str]:
    """(accepted, the sentence the Settings window shows) for a mirror that is not saved yet.

    One fetch, not the light's retries: somebody is waiting on the answer, and a mirror that
    does not answer now is not one to save.
    """
    why = refusal(mirror)
    if why:
        return False, why
    tarball = tarball_key(machine)
    if not tarball:
        return False, "nvm publishes no macOS tarball for {}".format(machine or platform.machine())
    releases, error = fetch_index(mirror, runner)
    if error:
        return False, error
    by_line, why = newest_by_line(releases, tarball)
    if not by_line:
        return False, "{}: {}".format(redact(index_url(mirror)), why)
    return True, "verified: newest {} for macOS {} ({}), from {} - {}".format(
        newest_of(by_line),
        machine or platform.machine(),
        tarball,
        redact(index_url(mirror)),
        INDEX_WORDS,
    )
