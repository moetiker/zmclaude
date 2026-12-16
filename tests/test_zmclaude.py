import os
import subprocess
import sys
import time
import types

import pytest
from conftest import SCRIPT


@pytest.fixture
def zurich(monkeypatch):
    """Local time with DST changes, as on the machines zmclaude runs on."""
    monkeypatch.setenv("TZ", "Europe/Zurich")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def free_days(z, capsys, start, days):
    z.call = lambda request, body, ns=None: {}
    z.cmd_free(types.SimpleNamespace(start=start, days=days, weekends=True,
                                     from_hour=8, to_hour=18, min=30))
    return [line.split()[1] for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize("start, days, expected", [
    # 2026-10-25 has 25 hours, 2027-03-28 has 23
    ("2026-10-24", 3, ["2026-10-24", "2026-10-25", "2026-10-26"]),
    ("2027-03-27", 3, ["2027-03-27", "2027-03-28", "2027-03-29"]),
])
def test_free_lists_each_day_once_across_dst(z, capsys, zurich, start, days, expected):
    assert free_days(z, capsys, start, days) == expected


def save(z, tmp_path, name, data=b"new"):
    z.get_msg = lambda msg_id: {}
    z.attachment_parts = lambda m: [("2", name)]
    z.fetch_rest = lambda path: data
    z.cmd_save(types.SimpleNamespace(id="1", part="2", dir=str(tmp_path / "out")))


@pytest.mark.parametrize("name, saved", [
    ("report.pdf", "report.pdf"),
    ("../../CLAUDE.md", "CLAUDE.md"),
    ("/etc/passwd", "passwd"),
    (".bashrc", "_.bashrc"),
    ("..", "_.."),
    ("", "part-2"),
    (None, "part-2"),
])
def test_save_keeps_attachment_names_inside_the_directory(z, tmp_path, name, saved):
    save(z, tmp_path, name)
    assert [p.name for p in (tmp_path / "out").iterdir()] == [saved]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["out"]


def test_save_never_overwrites(z, tmp_path):
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "a.pdf").write_bytes(b"old")
    save(z, tmp_path, "a.pdf")
    save(z, tmp_path, "a.pdf")
    out = tmp_path / "out"
    assert (out / "a.pdf").read_bytes() == b"old"
    assert sorted(p.name for p in out.iterdir()) == ["a-1.pdf", "a-2.pdf", "a.pdf"]


@pytest.mark.parametrize("url", [
    "https://mail.example.com/",
    "http://localhost:7070",
    "http://127.0.0.1:7070",
])
def test_check_url_accepts(z, url):
    assert z.check_url(url) == url.rstrip("/")


@pytest.mark.parametrize("url", [
    "http://mail.example.com",
    "ftp://mail.example.com",
    "mail.example.com",
])
def test_check_url_refuses(z, url):
    with pytest.raises(SystemExit, match="must start with https://"):
        z.check_url(url)


def test_write_private_tightens_existing_modes(z, tmp_path):
    folder = tmp_path / "cache"
    folder.mkdir(mode=0o755)
    folder.chmod(0o755)
    token = folder / "token"
    token.write_text("old")
    token.chmod(0o644)
    z.write_private(token, "new")
    assert token.read_text() == "new"
    assert folder.stat().st_mode & 0o777 == 0o700
    assert token.stat().st_mode & 0o777 == 0o600


def test_sync_keeps_signature_files_inside_signatures(z, tmp_path):
    answers = {
        "GetIdentitiesRequest": {"identity": []},
        "GetSignaturesRequest": {"signature": [
            {"id": "1", "name": "../../escape", "content": [{"type": "text/plain", "_content": "a"}]},
            {"id": "2", "name": ".hidden", "content": [{"type": "text/html", "_content": "b"}]},
            {"id": "3", "name": "Office", "content": [{"type": "text/plain", "_content": "c"}]},
        ]},
        "GetFilterRulesRequest": {},
    }
    z.call = lambda request, body, ns=None: answers[request]
    z.get_prefs = dict
    z.CONFIG_DIR = tmp_path / "config"
    z.RULES_FILE = z.CONFIG_DIR / "rules.toml"
    z.cmd_sync(None)
    names = sorted(p.name for p in (z.CONFIG_DIR / "signatures").iterdir())
    assert names == ["Office.txt", "_.._escape.txt", "hidden.html"]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["config"]


def run(tmp_path, url, *args):
    """Run the script as a user would, with a token and no config file."""
    token = tmp_path / ".cache" / "zmclaude" / "token"
    token.parent.mkdir(parents=True)
    token.write_text("token")
    env = dict(os.environ, HOME=str(tmp_path), ZMCLAUDE_CONFIG=str(tmp_path / "config"),
               ZIMBRA_URL=url, ZIMBRA_USER="jane@example.com")
    return subprocess.run([sys.executable, str(SCRIPT), *args], env=env, check=False,
                          capture_output=True, text=True, timeout=60)


def test_unreachable_server_is_a_message_not_a_traceback(tmp_path):
    # port 9 (discard) is closed on a CI runner and on a workstation
    result = run(tmp_path, "http://127.0.0.1:9", "search", "x")
    assert result.returncode == 1
    assert "cannot reach http://127.0.0.1:9" in result.stderr
    assert "Traceback" not in result.stderr


def test_missing_file_is_a_message(z, monkeypatch):
    def cmd_raw(args):
        raise FileNotFoundError(2, "No such file or directory", "/x/body.html")
    monkeypatch.setattr(z, "cmd_raw", cmd_raw)
    monkeypatch.setenv("ZIMBRA_URL", "https://mail.example.com")
    monkeypatch.setenv("ZIMBRA_USER", "jane@example.com")
    monkeypatch.setattr(sys, "argv", ["zmclaude", "raw", "1"])
    with pytest.raises(SystemExit) as exit_info:
        z.main()
    assert exit_info.value.code == "/x/body.html: No such file or directory"


def test_config_is_not_written_by_a_failing_init(tmp_path):
    env = dict(os.environ, ZMCLAUDE_CONFIG=str(tmp_path / "config"))
    result = subprocess.run([sys.executable, str(SCRIPT), "init", "http://mail.example.com",
                             "jane@example.com"], env=env, check=False,
                            capture_output=True, text=True)
    assert result.returncode == 1
    assert "must start with https://" in result.stderr
    assert not (tmp_path / "config").exists()


STRAY_STYLE = ('<html><head><style type="text/css">\r\n  .a { color: red; }\r\n'
               '    <![endif]-->\r\n  </style></head><body><p>Grüezi</p>'
               '<!--[if mso]><table><![endif]--></body></html>')


def test_fix_style_comments_removes_a_stray_endif(z):
    fixed, n = z.fix_style_comments(STRAY_STYLE)
    assert n == 1
    assert "<![endif]-->\r\n  </style>" not in fixed
    # conditional comments outside <style> are not touched
    assert fixed.endswith("<!--[if mso]><table><![endif]--></body></html>")


def test_fix_style_comments_removes_a_comment_end_without_start(z):
    # the style of an order confirmation lost its opening <!--
    text = "<style>\n  .a { color: red; }\n\n        -->\n    </style><!-- note -->"
    assert z.fix_style_comments(text) == ("<style>\n  .a { color: red; }\n\n    </style><!-- note -->", 1)


def test_fix_style_comments_keeps_a_wrapped_style(z):
    wrapped = "<style><!--\n.a { color: red; }\n--></style>"
    assert z.fix_style_comments(wrapped) == (wrapped, 0)


def test_fix_style_comments_keeps_paired_conditionals(z):
    paired = "<style><!--[if mso]>.a { color: red; }<![endif]--></style>"
    assert z.fix_style_comments(paired) == (paired, 0)


def mail(html_part, cte):
    return ("From: shop@example.com\r\nTo: jane@example.com\r\n"
            "Subject: =?UTF-8?Q?Das_iPhone_ist_erh=C3=A4ltlich?=\r\n"
            "MIME-Version: 1.0\r\nContent-Type: multipart/alternative; boundary=\"b\"\r\n\r\n"
            "--b\r\nContent-Type: text/plain; charset=\"utf-8\"\r\n"
            "Content-Transfer-Encoding: 8bit\r\n\r\nGrüezi\r\n"
            f"--b\r\nContent-Type: text/html; charset=\"utf-8\"\r\n"
            f"Content-Transfer-Encoding: {cte}\r\n\r\n{html_part}\r\n--b--\r\n").encode()


@pytest.mark.parametrize("cte", ["8bit", "quoted-printable", "base64"])
def test_fix_message_repairs_the_html_part(z, cte):
    import base64
    import email
    import quopri
    body = STRAY_STYLE.encode()
    encoded = {"8bit": body,
               "quoted-printable": quopri.encodestring(body),
               "base64": base64.encodebytes(body)}[cte].decode()
    fixed, n = z.fix_message(mail(encoded, cte))
    assert n == 1
    msg = email.message_from_bytes(fixed)
    plain, html_part = msg.get_payload()
    assert plain.get_payload(decode=True).decode() == "Grüezi"
    assert html_part["Content-Transfer-Encoding"] == cte
    text = html_part.get_payload(decode=True).decode()
    assert "<![endif]-->\r\n  </style>" not in text and "Grüezi" in text
    assert b"Subject: =?UTF-8?Q?Das_iPhone_ist_erh=C3=A4ltlich?=\r\n" in fixed


def test_fix_message_without_stray_endif_changes_nothing(z):
    raw = mail("<html><body><p>ok</p></body></html>", "8bit")
    assert z.fix_message(raw) == (raw, 0)


def fixhtml(z, raw, trash=False):
    calls = []
    def call(request, body, ns=None):
        calls.append((request, body))
        if request == "GetMsgRequest" and body["m"]["id"] == "7":
            return {"m": [{"id": "7", "l": "2", "f": "u", "d": 1792733962000, "tn": "shop"}]}
        if request == "AddMsgRequest":
            return {"m": [{"id": "8"}]}
        return {"m": [{"mp": [{"ct": "text/html", "body": True, "content": "<p>ok</p>"}]}]}
    z.call = call
    z.fetch_rest = lambda path: raw
    z.upload_data = lambda data, name, ctype: "aid-1"
    z.cmd_fixhtml(types.SimpleNamespace(id="7", trash=trash))
    return calls


def test_fixhtml_imports_the_copy_like_the_original(z, capsys):
    calls = fixhtml(z, mail(STRAY_STYLE, "8bit"))
    add = next(body for request, body in calls if request == "AddMsgRequest")
    assert add == {"m": {"l": "2", "f": "u", "d": 1792733962000, "tn": "shop", "aid": "aid-1"}}
    assert not any(request == "MsgActionRequest" for request, _ in calls)
    assert "8" in capsys.readouterr().out


def test_fixhtml_trash_moves_the_original(z):
    calls = fixhtml(z, mail(STRAY_STYLE, "8bit"), trash=True)
    assert ("MsgActionRequest", {"action": {"op": "trash", "id": "7"}}) in calls


def test_trash_moves_all_messages_in_one_request(z, capsys):
    calls = []
    z.call = lambda request, body, ns=None: calls.append((request, body)) or {}
    z.cmd_trash(types.SimpleNamespace(ids=["acct:1", "acct:2"]))
    assert calls == [("MsgActionRequest", {"action": {"op": "trash", "id": "acct:1,acct:2"}})]
    assert "2 message(s)" in capsys.readouterr().out


def test_fixhtml_with_nothing_to_fix_imports_nothing(z):
    with pytest.raises(SystemExit, match="nothing to fix"):
        fixhtml(z, mail("<html><body>ok</body></html>", "8bit"))


def login(z, tmp_path, monkeypatch, answers, gui=True):
    """Run login with dialog answers in order; return the AuthRequest bodies."""
    asked, auth = [], []
    def run(cmd, **_):
        asked.append(cmd)
        out = answers.pop(0)
        return types.SimpleNamespace(returncode=0 if out else 1, stdout=out + "\n")
    def soap(request, body, token=None, ns=None):
        auth.append(body)
        if "password" in body:
            return {"twoFactorAuthRequired": {"_content": "true"}, "authToken": [{"_content": "half"}]}
        return {"authToken": [{"_content": "full"}], "lifetime": 3600000}
    monkeypatch.delenv("ZIMBRA_PASSWORD", raising=False)
    monkeypatch.setattr(z.shutil, "which", lambda name: "/usr/bin/zenity" if name == "zenity" else None)
    monkeypatch.setattr(z.subprocess, "run", run)
    z.soap = soap
    z.TOKEN_FILE = tmp_path / "token"
    z.cmd_login(types.SimpleNamespace(gui=gui))
    return asked, auth


def test_login_gui_asks_password_and_code_in_dialogs(z, tmp_path, monkeypatch):
    asked, auth = login(z, tmp_path, monkeypatch, ["secret", "123456"])
    assert asked[0][-1] == "--password"
    assert asked[1][-2:] == ["--text", "2FA code"]
    assert auth[0]["password"] == {"_content": "secret"}
    assert auth[1]["twoFactorCode"] == {"_content": "123456"}
    assert (tmp_path / "token").read_text() == "full"


def test_login_gui_cancelled_sends_nothing(z, tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="cancelled"):
        login(z, tmp_path, monkeypatch, [""])
    assert not (tmp_path / "token").exists()


def test_login_without_terminal_does_not_send_an_empty_password(z, monkeypatch):
    monkeypatch.delenv("ZIMBRA_PASSWORD", raising=False)
    monkeypatch.setattr(sys, "stdin", types.SimpleNamespace(isatty=lambda: False, readline=lambda: ""))
    z.soap = lambda *a, **k: pytest.fail("AuthRequest sent")
    with pytest.raises(SystemExit, match="--gui"):
        z.cmd_login(types.SimpleNamespace(gui=False))


@pytest.mark.parametrize("found, platform, program", [
    ({"zenity", "kdialog"}, "linux", "zenity"),
    ({"kdialog"}, "linux", "kdialog"),
    (set(), "darwin", "osascript"),
])
def test_dialog_command_picks_the_available_program(z, monkeypatch, found, platform, program):
    monkeypatch.setattr(z.shutil, "which", lambda name: name if name in found else None)
    monkeypatch.setattr(z.sys, "platform", platform)
    assert z.dialog_command("2FA code: ", False)[0] == program


ORIGINAL = {"id": "7", "mid": "<m7@example.org>", "su": "AW: Offer", "d": 1792733962000,
            "e": [{"t": "f", "a": "bob@example.org", "p": "Bob"},
                  {"t": "t", "a": "jane@example.com"},
                  {"t": "t", "a": "anna@example.com"}],
            "mp": [{"part": "1", "ct": "text/plain", "body": True, "content": "Hi"}]}
IDENTITIES = [{"id": "i1", "name": "DEFAULT", "_attrs": {"zimbraPrefFromAddress": "jane@example.com"}},
              {"id": "i2", "name": "Anna", "_attrs": {"zimbraPrefFromAddress": "anna@example.com"}}]
PASTED = {"id": "9", "mp": [{"part": "1", "ct": "multipart/related", "mp": [
    {"part": "1.1", "ct": "text/html", "body": True, "content": "<img src='cid:x1'>"},
    {"part": "1.2", "ct": "image/png", "ci": "<x1>", "cd": "inline", "filename": "image.png"}]}]}


def draft(z, tmp_path, monkeypatch, *argv, old=None, text="<div>Thanks</div><div><br></div>"):
    """Run zmclaude draft 7 with argv; return the saved message and the output."""
    saved = []
    def call(request, body, ns=None):
        if request == "GetIdentitiesRequest":
            return {"identity": IDENTITIES}
        if request == "GetSignaturesRequest":
            return {"signature": [{"id": "s1", "name": "work",
                                   "content": [{"type": "text/html", "_content": "<div>Jane</div>"}]}]}
        if request == "SaveDraftRequest":
            saved.append(body["m"])
            return {"m": [{"id": "10"}]}
        return {}
    z.call = call
    z.get_msg = lambda msg_id, rich=False: ORIGINAL if msg_id == "7" else old
    z.fetch_rest = lambda path: b"From: jane@example.com\r\n\r\nold draft\r\n"
    z.CONFIG_DIR = tmp_path
    z.RULES_FILE = tmp_path / "rules.toml"
    body = tmp_path / "body.html"
    body.write_text(text)
    monkeypatch.setattr(sys, "argv", ["zmclaude", "draft", "7", str(body), "--signature", "work", *argv])
    monkeypatch.setattr(z, "load_settings", lambda: (z.URL, z.USER, z.FROM_NAME))
    z.main()
    return saved


def test_reply_all_keeps_a_colleague_one_can_send_as(z, tmp_path, monkeypatch):
    saved = draft(z, tmp_path, monkeypatch, "--all")
    assert [(e["t"], e["a"]) for e in saved[0]["e"]][1:] == [("t", "bob@example.org"), ("c", "anna@example.com")]


@pytest.mark.parametrize("subject, expected", [
    ("AW: Offer", "Re: AW: Offer"),
    ("Re: Re: Offer", "Re: Offer"),
    ("Fwd: Offer", "Re: Offer"),
])
def test_reply_subject_follows_the_web_client(z, tmp_path, monkeypatch, subject, expected):
    monkeypatch.setitem(ORIGINAL, "su", subject)
    saved = draft(z, tmp_path, monkeypatch)
    assert saved[0]["su"]["_content"] == expected


def test_reply_subject_option_is_taken_as_is(z, tmp_path, monkeypatch):
    saved = draft(z, tmp_path, monkeypatch, "--subject", "New topic")
    assert saved[0]["su"]["_content"] == "New topic"


@pytest.mark.parametrize("blank", ["", "<div><br></div>", "<div><br></div>\n<div><br></div>\n"])
def test_one_blank_line_before_the_signature(z, tmp_path, monkeypatch, blank):
    saved = draft(z, tmp_path, monkeypatch, text="<div>Thanks</div>" + blank)
    rich = saved[0]["mp"][0]["mp"][1]["content"]["_content"]
    assert "<div>Thanks</div><div><br></div></div><div id=\"s1\"" in rich


def test_update_keeps_a_copy_of_the_old_draft(z, tmp_path, monkeypatch, capsys):
    saved = draft(z, tmp_path, monkeypatch, "--update", "9", old={"id": "9", "mp": []})
    assert saved[0]["id"] == "9"
    copies = list((tmp_path / "backup").glob("*-9.eml"))
    assert len(copies) == 1 and copies[0].read_bytes().endswith(b"old draft\r\n")
    assert str(copies[0]) in capsys.readouterr().out


def test_update_refuses_to_drop_pasted_images(z, tmp_path, monkeypatch):
    with pytest.raises(SystemExit, match="image.png"):
        draft(z, tmp_path, monkeypatch, "--update", "9", old=PASTED)
    assert not (tmp_path / "backup").exists()


def test_update_drops_images_when_asked(z, tmp_path, monkeypatch):
    saved = draft(z, tmp_path, monkeypatch, "--update", "9", "--drop-images", old=PASTED)
    assert saved[0]["id"] == "9"


def test_update_keeps_pasted_images_the_text_still_shows(z, tmp_path, monkeypatch, capsys):
    saved = draft(z, tmp_path, monkeypatch, "--update", "9", old=PASTED,
                  text="<div>See <img src='cid:x1'></div>")
    related = saved[0]["mp"][0]["mp"][1]["mp"][1:]
    assert related == [{"ci": "x1", "attach": {"mp": [{"mid": "9", "part": "1.2"}]}}]
    assert "image x1 kept from 9" in capsys.readouterr().out


def test_images_from_takes_pasted_images_into_a_new_draft(z, tmp_path, monkeypatch):
    saved = draft(z, tmp_path, monkeypatch, "--images-from", "9", old=PASTED,
                  text="<div>See <img src='cid:x1'></div>")
    assert "id" not in saved[0]
    assert saved[0]["mp"][0]["mp"][1]["mp"][1]["attach"]["mp"] == [{"mid": "9", "part": "1.2"}]


def test_reply_to_adds_a_recipient_once(z, tmp_path, monkeypatch):
    saved = draft(z, tmp_path, monkeypatch, "--to", "carl@example.org", "--to", "Bob@example.org")
    assert [(e["t"], e["a"]) for e in saved[0]["e"]][1:] == [("t", "bob@example.org"),
                                                            ("t", "carl@example.org")]


def test_reply_text_is_wrapped(z, tmp_path, monkeypatch):
    saved = draft(z, tmp_path, monkeypatch, "--wrap", "10", text="<div>aaaa bbbb cccc</div>")
    rich = saved[0]["mp"][0]["mp"][1]["content"]["_content"]
    assert "<div>aaaa bbbb<br>cccc</div>" in rich


def test_wrap_comes_from_the_config(z, tmp_path, monkeypatch):
    (tmp_path / "config.toml").write_text("wrap = 0\n")
    text = "<div>" + "word " * 40 + "</div>"
    saved = draft(z, tmp_path, monkeypatch, text=text)
    assert "<br>" not in saved[0]["mp"][0]["mp"][1]["content"]["_content"].split("<div><br>")[0]


@pytest.mark.parametrize("fragment, width, expected", [
    ("<div>aaaa bbbb cccc</div>", 9, "<div>aaaa bbbb<br>cccc</div>"),
    ("<div>aaaa bbbb cccc</div>", 8, "<div>aaaa<br>bbbb<br>cccc</div>"),
    # tags do not count, entities count as one character
    ("<div><b>aaaa</b> b&amp;b cc</div>", 8, "<div><b>aaaa</b> b&amp;b<br>cc</div>"),
    # the space may sit in an earlier text node
    ("<div>aaaa <b>bbbbbb</b></div>", 8, "<div>aaaa<br><b>bbbbbb</b></div>"),
    ("<div>aaaaaaaaaaaa bb</div>", 8, "<div>aaaaaaaaaaaa<br>bb</div>"),
    ("<div>aaaa<br>bbbb</div><div>cccc</div>", 4, "<div>aaaa<br>bbbb</div><div>cccc</div>"),
    ("<blockquote>aaaa bbbb cccc</blockquote>", 8, "<blockquote>aaaa bbbb cccc</blockquote>"),
    ("<div>aaaa bbbb cccc</div>", 0, "<div>aaaa bbbb cccc</div>"),
])
def test_wrap_html(z, fragment, width, expected):
    assert z.wrap_html(fragment, width) == expected


@pytest.mark.parametrize("fragment, expected", [
    # a line break between two divs is no blank line
    ("<div>Kind regards</div>\n<div>Jane</div>\n", "Kind regards\nJane"),
    ("<div>Hi</div>\n<div><br></div>\n<div>Text\nmore</div>", "Hi\n\nText more"),
    ("<pre>a\n  b</pre>", "a\n  b"),
])
def test_html_to_text_treats_source_line_breaks_as_spaces(z, fragment, expected):
    assert z.html_to_text(fragment) == expected


ATTACHED_MAIL = {"id": "9", "mp": [{"part": "1", "ct": "multipart/mixed", "mp": [
    {"part": "1.1", "ct": "text/html", "body": True, "content": "<div>Hi</div>"},
    {"part": "1.2", "ct": "message/rfc822", "cd": "attachment", "filename": "old.eml", "mp": [
        {"part": "1.2.1", "ct": "multipart/mixed", "mp": [
            {"part": "1.2.1.1", "ct": "text/plain", "body": True, "content": "x"},
            {"part": "1.2.1.2", "ct": "image/png", "cd": "attachment", "filename": "sketch.png"},
            {"part": "1.2.1.3", "ct": "image/png", "ci": "<c1>", "filename": "logo.png"}]}]}]}]}


def test_lost_parts_counts_an_attached_mail_as_one_attachment(z):
    assert z.lost_parts(ATTACHED_MAIL, set(), {"old.eml"}) == []
    assert z.lost_parts(ATTACHED_MAIL, set(), set()) == ["old.eml"]


def test_attachments_still_lists_the_parts_of_an_attached_mail(z):
    assert [name for _, name, *_ in z.attachment_parts(ATTACHED_MAIL)] == [
        "old.eml", "sketch.png", "logo.png"]


# Apple Mail puts a scanned PDF inline between two text parts; Zimbra marks
# all three as body parts
INLINE_PDF = {"id": "7", "mp": [{"part": "TEXT", "ct": "multipart/mixed", "mp": [
    {"part": "1", "ct": "text/plain", "body": True, "content": "Hi"},
    {"part": "2", "ct": "application/pdf", "cd": "inline", "body": True,
     "filename": "Scan.pdf", "s": 416842},
    {"part": "3", "ct": "text/plain", "body": True, "content": "Jane"}]}]}


def test_attachments_lists_a_named_inline_part(z):
    assert z.attachment_parts(INLINE_PDF) == [("2", "Scan.pdf", "application/pdf", 416842)]


def test_backup_removes_copies_older_than_a_week(z):
    z.BACKUP_DIR.mkdir()
    old, recent = z.BACKUP_DIR / "old.eml", z.BACKUP_DIR / "recent.eml"
    for path, days in ((old, 8), (recent, 6)):
        path.write_bytes(b"x")
        stamp = time.time() - days * 86400
        os.utime(path, (stamp, stamp))
    z.backup("5", b"new")
    assert not old.exists() and recent.exists()
    assert len(list(z.BACKUP_DIR.glob("*-5.eml"))) == 1


def test_fixhtml_keeps_a_copy_of_the_original(z):
    fixhtml(z, mail(STRAY_STYLE, "8bit"))
    assert len(list(z.BACKUP_DIR.glob("*-7.eml"))) == 1


@pytest.mark.parametrize("start, end, expected", [
    ("2026-12-05", None, ("20261205", "20261205", True)),
    ("2026-11-30", "2026-12-04", ("20261130", "20261204", True)),
    ("2026-12-02 08:00", None, ("20261202T080000", "20261202T090000", False)),
    ("2026-12-02 08:00", "17:30", ("20261202T080000", "20261202T173000", False)),
    ("2026-12-02 22:00", "2026-12-03 01:00", ("20261202T220000", "20261203T010000", False)),
])
def test_event_times(z, start, end, expected):
    assert z.event_times(start, end) == expected


@pytest.mark.parametrize("start, end", [
    ("2026-12-05", "2026-12-04"),
    ("2026-12-02 08:00", "07:00"),
    ("2026-12-02 8 Uhr", None),
    ("2026-12-02", "17:00"),
])
def test_event_times_rejects(z, start, end):
    with pytest.raises(SystemExit):
        z.event_times(start, end)


FOLDERS = {"folder": [{"folder": [
    {"id": "10", "name": "Calendar", "view": "appointment"},
    {"id": "2", "name": "Inbox", "view": "message"},
    {"id": "20", "name": "Work", "view": "appointment",
     "folder": [{"id": "21", "name": "Team", "view": "appointment"}]},
    {"id": "30", "name": "Shared", "view": "appointment",
     "link": [{"id": "31", "name": "Team", "view": "appointment"}]},
]}]}


def test_find_calendar(z):
    z.call = lambda request, body, ns=None: FOLDERS
    assert z.find_calendar("calendar") == "10"
    assert z.find_calendar("Work/Team") == "21"
    assert z.find_calendar("31") == "31"
    with pytest.raises(SystemExit, match="ambiguous"):
        z.find_calendar("Team")
    with pytest.raises(SystemExit, match="no calendar"):
        z.find_calendar("Inbox")


def test_event_sends_no_invitation(z, capsys):
    sent = []

    def call(request, body, ns=None):
        sent.append((request, body))
        if request == "GetPrefsRequest":
            return {"_attrs": {"zimbraPrefTimeZoneId": "Europe/Zurich"}}
        return {"calItemId": "99"}

    z.call = call
    z.cmd_event(types.SimpleNamespace(subject="Power off", start="2026-12-04 17:00", end="18:00",
                                      calendar=None, location="Lab", description="unplug all",
                                      free=True))
    request, body = sent[-1]
    comp = body["m"]["inv"]["comp"][0]
    assert request == "CreateAppointmentRequest" and body["m"]["l"] == "10"
    assert comp["s"] == {"d": "20261204T170000", "tz": "Europe/Zurich"}
    assert comp["fb"] == "F" and comp["loc"] == "Lab" and "at" not in comp
    assert "event 99 saved" in capsys.readouterr().out
