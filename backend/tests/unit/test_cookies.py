"""Unit tests for the Cookie header parser (core/cookies.parse_cookie_header).

The parser must be ALLERGY-PROOF: one malformed pair in the browser's jar (a
leftover experiment, an extension cookie, a fragment with no ``=``) may NOT hide
the well-formed session cookie that comes after it. The stdlib SimpleCookie
parser stops at the first bad chunk - which is exactly the production incident
this file guards against (login 200, then every /auth/me 401 in ~3 ms because
the session token never survived parsing).
"""

from __future__ import annotations

from marketpulse.core.cookies import SESSION_COOKIE, parse_cookie_header


def test_parses_a_simple_session_cookie() -> None:
    cookies = parse_cookie_header(f"{SESSION_COOKIE}=tok-123")
    assert cookies[SESSION_COOKIE] == "tok-123"


def test_multiple_cookies_all_survive() -> None:
    cookies = parse_cookie_header("a=1; mp_session=tok; mp_csrf=csrf")
    assert cookies == {"a": "1", "mp_session": "tok", "mp_csrf": "csrf"}


def test_malformed_pair_before_session_does_not_hide_it() -> None:
    # SimpleCookie DROPS mp_session here (stops at the bad chunk); the manual
    # parser must keep it. This is the exact header shape from the incident.
    cookies = parse_cookie_header("weird=[object Object]; mp_session=tok")
    assert cookies[SESSION_COOKIE] == "tok"


def test_bare_fragment_without_equals_is_skipped_not_fatal() -> None:
    cookies = parse_cookie_header("leftover; mp_session=tok; also_broken")
    assert cookies[SESSION_COOKIE] == "tok"


def test_empty_and_whitespace_chunks_are_ignored() -> None:
    cookies = parse_cookie_header("  ;  a=1 ;  ; mp_session=tok; ")
    assert cookies == {"a": "1", "mp_session": "tok"}


def test_quoted_values_are_unwrapped() -> None:
    cookies = parse_cookie_header('mp_session="tok"; a="b c"')
    assert cookies["mp_session"] == "tok"
    assert cookies["a"] == "b c"


def test_empty_value_is_kept_so_callers_can_distinguish() -> None:
    cookies = parse_cookie_header("ghost=; mp_session=tok")
    assert cookies["ghost"] == ""
    assert cookies[SESSION_COOKIE] == "tok"


def test_spaces_around_names_and_values_are_stripped() -> None:
    cookies = parse_cookie_header("  mp_session =  tok  ")
    assert cookies["mp_session"] == "tok"


def test_garbage_header_resolves_to_no_cookies_not_a_crash() -> None:
    assert parse_cookie_header("") == {}
    assert parse_cookie_header("   ") == {}
    assert parse_cookie_header(";;") == {}
