import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from telegram_bot.handlers import mirror as mirror_handler
from telegram_bot.services.sourceforge import (
    SourceForgeBlockedError,
    SourceForgeEmptyDownloadError,
    SourceForgeUrlError,
    download_sourceforge_file,
    is_sourceforge_url,
    mirror_error_text,
    parse_sourceforge_url,
)

RELEASE = (
    "https://sourceforge.net/projects/sevenzip/files/7-Zip/26.06/"
    "7z2606-linux-x64.tar.xz/download"
)


class SourceForgeParsingTests(unittest.TestCase):
    def test_download_link_is_accepted_with_version_and_file_name(self):
        info = parse_sourceforge_url(RELEASE)
        self.assertEqual(info["project"], "sevenzip")
        self.assertEqual(info["fileName"], "7z2606-linux-x64.tar.xz")
        self.assertEqual(info["version"], "26.06")
        self.assertEqual(
            info["downloadUrl"],
            "https://sourceforge.net/projects/sevenzip/files/7-Zip/26.06/"
            "7z2606-linux-x64.tar.xz/download",
        )

    def test_link_without_download_suffix_is_normalized(self):
        info = parse_sourceforge_url(RELEASE[: -len("/download")])
        self.assertEqual(info["fileName"], "7z2606-linux-x64.tar.xz")
        self.assertTrue(info["downloadUrl"].endswith("/download"))

    def test_direct_mirror_link_is_accepted(self):
        info = parse_sourceforge_url(
            "https://downloads.sourceforge.net/project/sevenzip/7-Zip/26.06/7z2606-linux-x64.tar.xz"
        )
        self.assertEqual(info["project"], "sevenzip")
        self.assertEqual(info["fileName"], "7z2606-linux-x64.tar.xz")

    def test_percent_encoded_path_is_decoded(self):
        info = parse_sourceforge_url(
            "https://sourceforge.net/projects/myproj/files/release%201.0/My%20Tool.zip/download"
        )
        self.assertEqual(info["fileName"], "My Tool.zip")

    def test_project_and_folder_pages_are_rejected(self):
        for url in (
            "https://sourceforge.net/projects/sevenzip/",
            "https://sourceforge.net/projects/sevenzip/files/",
            "https://sourceforge.net/projects/sevenzip/files/7-Zip/",
            "https://example.com/projects/sevenzip/files/7-Zip/26.06/x.tar.xz/download",
        ):
            with self.subTest(url=url):
                with self.assertRaises(SourceForgeUrlError):
                    parse_sourceforge_url(url)

    def test_host_check_rejects_lookalike_domains(self):
        self.assertFalse(is_sourceforge_url("https://sourceforge.net.evil.example/x/download"))
        self.assertFalse(is_sourceforge_url("ftp://sourceforge.net/projects/a/files/b/1.0/c.zip"))
        self.assertTrue(is_sourceforge_url(RELEASE))


class SourceForgeErrorTextTests(unittest.TestCase):
    def test_url_error_is_passed_through(self):
        self.assertTrue(
            mirror_error_text(SourceForgeUrlError("Not a SourceForge link.")).startswith("✗ Not a SourceForge link.")
        )

    def test_blocked_page_names_the_workaround(self):
        text = mirror_error_text(SourceForgeBlockedError("SourceForge answered with a web page"))
        self.assertIn("web page", text)

    def test_empty_download_is_reported(self):
        self.assertIn("empty", mirror_error_text(SourceForgeEmptyDownloadError("SourceForge returned an empty file.")))

    def test_missing_file_maps_to_404_hint(self):
        error = RuntimeError("nope")
        error.response = SimpleNamespace(status_code=404)
        import requests

        text = mirror_error_text(requests.HTTPError("404", response=error.response))
        self.assertIn("no file at that path", text)


class _FakeResponse:
    def __init__(self, chunks, headers=None, url="https://mirror.example/file.bin"):
        self._chunks = chunks
        self.headers = headers or {}
        self.url = url

    def raise_for_status(self):
        return None

    def iter_content(self, chunk_size=1):
        yield from self._chunks

    def close(self):
        return None


class SourceForgeDownloadTests(unittest.TestCase):
    def test_download_writes_file_and_reports_progress(self):
        import tempfile

        seen = []
        payload = [b"abc", b"def"]

        class Session:
            def get(self, url, **kwargs):
                return _FakeResponse(payload, {"Content-Length": "6"}, url="https://mirror.example/file.bin")

        with tempfile.TemporaryDirectory() as directory:
            result = download_sourceforge_file(
                RELEASE,
                directory,
                on_progress=lambda written, total: seen.append((written, total)),
                session=Session(),
                resolve=lambda url, session=None: {
                    "url": "https://mirror.example/file.bin",
                    "fileName": "7z2606-linux-x64.tar.xz",
                    "contentType": "application/octet-stream",
                    "size": 6,
                },
            )
            self.assertEqual(result["size"], 6)
            self.assertEqual(result["fileName"], "7z2606-linux-x64.tar.xz")
            self.assertEqual(seen[-1], (6, 6))
            with open(result["filePath"], "rb") as handle:
                self.assertEqual(handle.read(), b"abcdef")

    def test_partial_download_is_removed_when_bytes_do_not_match(self):
        import os
        import tempfile

        class Session:
            def get(self, url, **kwargs):
                return _FakeResponse([b"abc"], {"Content-Length": "9"})

        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(IOError):
                download_sourceforge_file(
                    RELEASE,
                    directory,
                    session=Session(),
                    resolve=lambda url, session=None: {
                        "url": "https://mirror.example/file.bin",
                        "fileName": "x.bin",
                        "contentType": "application/octet-stream",
                        "size": 9,
                    },
                )
            self.assertEqual(os.listdir(directory), [])


class MirrorHandlerTests(unittest.IsolatedAsyncioTestCase):
    def _update(self):
        message = SimpleNamespace(
            chat_id=-1001,
            message_id=5,
            reply_text=AsyncMock(return_value=SimpleNamespace(edit_text=AsyncMock(), delete=AsyncMock())),
        )
        user = SimpleNamespace(id=42, username=None, first_name="tester")
        return SimpleNamespace(message=message, effective_message=message, effective_user=user)

    async def test_usage_hint_without_argument(self):
        update = self._update()
        await mirror_handler.mirror(update, SimpleNamespace(args=[]))
        self.assertIn("Format: /mirror", update.message.reply_text.await_args.args[0])

    async def test_non_sourceforge_link_is_rejected(self):
        update = self._update()
        await mirror_handler.mirror(update, SimpleNamespace(args=["https://example.com/x.zip"]))
        self.assertIn("SourceForge", update.message.reply_text.await_args.args[0])

    async def test_missing_drive_folder_is_reported(self):
        update = self._update()
        with patch.object(mirror_handler, "DRIVE_FOLDER_ID", ""):
            await mirror_handler.mirror(update, SimpleNamespace(args=[RELEASE]))
        self.assertIn("DRIVE_FOLDER_ID", update.message.reply_text.await_args.args[0])

    async def test_successful_mirror_replies_with_drive_link(self):
        import tempfile
        import os

        update = self._update()
        directory = tempfile.mkdtemp()
        file_path = os.path.join(directory, "7z2606-linux-x64.tar.xz")
        with open(file_path, "wb") as handle:
            handle.write(b"payload")

        calls = []
        result = {
            "filePath": file_path,
            "fileName": "7z2606-linux-x64.tar.xz",
            "size": 7,
            "project": "sevenzip",
            "version": "26.06",
            "sourceUrl": RELEASE,
        }

        def download(*args, **kwargs):
            calls.append((args, kwargs))
            return result
        delivered = {}

        async def fake_deliver(status_msg, text, **kwargs):
            delivered["text"] = text

        with (
            patch.object(mirror_handler, "DRIVE_FOLDER_ID", "folder-1"),
            patch.object(mirror_handler, "download_sourceforge_file", download),
            patch.object(
                mirror_handler,
                "_upload_to_drive_guarded",
                AsyncMock(return_value="https://drive.google.com/file/d/abc/view"),
            ),
            patch.object(mirror_handler, "deliver_fresh_message", fake_deliver),
        ):
            await mirror_handler.mirror(update, SimpleNamespace(args=[RELEASE], bot=SimpleNamespace()))

        self.assertEqual(len(calls), 1)
        self.assertIn("https://drive.google.com/file/d/abc/view", delivered["text"])
        self.assertIn("7z2606-linux-x64.tar.xz", delivered["text"])
        self.assertFalse(os.path.exists(file_path))


if __name__ == "__main__":
    unittest.main()
