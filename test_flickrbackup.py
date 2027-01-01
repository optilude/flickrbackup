import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree

from flickrapi.exceptions import FlickrError
from requests.exceptions import ConnectionError

from flickrbackup import FlickrBackup, load_owner_clients, main


class AccountConfigTests(unittest.TestCase):
    def test_favorites_use_configured_caches_and_select_cookies_by_uploader(self):
        primary = Mock()
        primary.test.login.return_value = ElementTree.fromstring(
            '<rsp><user id="primary-id"><username>Primary</username></user></rsp>'
        )
        primary.favorites_getList.return_value = ElementTree.fromstring("""
            <rsp><photos pages="1" total="2">
                <photo id="10" owner="uploader-id" datetaken="2025-01-01"/>
                <photo id="11" owner="other" datetaken="2025-01-01"
                       url_o="https://example.com/other.jpg"/>
            </photos></rsp>
        """)
        uploader = Mock()
        uploader.test.login.return_value = ElementTree.fromstring(
            '<rsp><user id="uploader-id"><username>Uploader</username></user></rsp>'
        )
        uploader.photos_getSizes.return_value = ElementTree.fromstring("""
            <rsp><sizes><size label="Original" source="https://example.com/original.jpg"/></sizes></rsp>
        """)

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "uploader-cache").mkdir()
            (root / "flickrbackup.ini").write_text(
                "[token-caches]\nPrimary = primary-cache\nUploader = uploader-cache\n"
                "[web-sessions]\nprimary = primary.json\nuploader = uploader%session.json\n"
            )
            for filename, account in [("primary.json", "primary"), ("uploader%session.json", "uploader")]:
                (root / filename).write_text(json.dumps({
                    "cookies": [{"name": "account", "value": account, "domain": ".flickr.com"}],
                }))
            args = ["flickrbackup.py", "--config", str(root / "flickrbackup.ini"),
                    "--username", "PRIMARY", "--favorites", "--single-threaded",
                    "--from", "2025-01-01", str(root / "dest")]
            owner_download = Mock()
            primary_download = Mock()
            for session in (owner_download, primary_download):
                session.get.return_value.headers = {}
                session.get.return_value.iter_content.return_value = [b"test photo"]
            with patch("sys.argv", args), \
                    patch.dict(os.environ, {"FLICKR_API_KEY": "key", "FLICKR_API_SECRET": "secret"}), \
                    patch("flickrbackup.flickrapi.FlickrAPI", side_effect=[uploader, primary]) as api, \
                    patch("flickrbackup.requests.Session", side_effect=[owner_download, primary_download]):
                main()

            self.assertEqual([call.kwargs["token_cache_location"] for call in api.call_args_list],
                             [str(root / "uploader-cache"), str(root / "primary-cache")])
            self.assertEqual([call.args for call in api.call_args_list], [("key", "secret")] * 2)
            owner_download.get.assert_called_once_with("https://example.com/original.jpg", stream=True)
            owner_download.cookies.set.assert_called_once_with("account", "uploader", domain=".flickr.com", path="/")
            primary_download.get.assert_called_once_with("https://example.com/other.jpg", stream=True)
            primary_download.cookies.set.assert_called_once_with("account", "primary", domain=".flickr.com", path="/")
            uploader.favorites_getList.assert_not_called()

    def test_explicit_paths_override_configured_defaults_and_owner_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "flickrbackup.ini"
            config.write_text(
                "[flickr]\napi_key = ini-key\napi_secret = ini-secret\n"
                "[token-caches]\nprimary = config-cache\nuploader = config-uploader-cache\n"
                "[web-sessions]\nprimary = config-session.json\n"
            )
            session = root / "override.json"
            session.write_text('{"cookies": []}')
            ids = root / "retry.txt"
            ids.write_text("12\n")
            args = ["flickrbackup.py", "--config", str(config), "--username", "primary",
                    "--token-cache", "cli-cache", "--web-session", str(session),
                    "--favorites", "--owner-token-cache", "UPLOADER=cli-uploader-cache",
                    "--download", str(ids), str(root)]
            with patch("sys.argv", args), patch.dict(os.environ, {
                        "FLICKR_API_KEY": "", "FLICKR_API_SECRET": "",
                    }), patch("flickrbackup.load_owner_clients", return_value=({}, {})) as owners, \
                    patch("flickrbackup.FlickrBackup") as backup:
                main()

            kwargs = backup.call_args.kwargs
            self.assertEqual(kwargs["token_cache"], "cli-cache")
            self.assertEqual(kwargs["web_session"], {"cookies": []})
            self.assertEqual(kwargs["username"], "primary")
            backup.return_value.download.assert_called_once_with(["12"], None)
            key, secret, caches, _ = owners.call_args.args
            self.assertEqual((key, secret), ("ini-key", "ini-secret"))
            self.assertEqual(dict(caches), {"uploader": "cli-uploader-cache"})

    def test_named_account_rejects_wrong_cached_login(self):
        api = Mock()
        api.test.login.return_value = ElementTree.fromstring(
            '<rsp><user id="other-id"><username>other</username></user></rsp>'
        )
        with patch("flickrbackup.flickrapi.FlickrAPI", return_value=api):
            with self.assertRaisesRegex(ValueError, "belongs to other, not primary"):
                FlickrBackup("unused", username="primary", token_cache="wrong-cache")
        api.get_request_token.assert_not_called()

    def test_temporary_login_error_leaves_cached_token_in_place(self):
        api = Mock()
        token = api.token_cache.token
        error = FlickrError("Service currently unavailable", code=105)
        api.test.login.side_effect = error

        with patch("flickrbackup.flickrapi.FlickrAPI", return_value=api):
            with self.assertRaises(FlickrError) as result:
                FlickrBackup("unused", username="primary")

        self.assertIs(result.exception, error)
        self.assertIs(api.token_cache.token, token)
        api.get_request_token.assert_not_called()


class FindMissingTests(unittest.TestCase):
    def test_scan_without_stamp_preserves_percent_escaped_urls(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / "missing.csv"
            url = "https://example.com/original.jpg?signature=abc%2Fdef"
            (root / "12.jpg.txt").write_text(f"[Information]\nid = 12\nurl = {url}\n")

            with patch("sys.argv", ["flickrbackup.py", "--find-missing", str(output), str(root)]), \
                    patch("flickrbackup.flickrapi.FlickrAPI") as api:
                main()

            with output.open(newline="", encoding="utf-8") as file:
                self.assertEqual(list(csv.reader(file))[1:], [["12", url, str(root)]])
            api.assert_not_called()


class FavoritesBackupTests(unittest.TestCase):
    def test_owner_token_downloads_originals_for_both_favorites_modes(self):
        primary = Mock()
        owner = Mock()
        owner.test.login.return_value = ElementTree.fromstring(
            '<rsp><user id="owner-id"><username>uploader</username></user></rsp>'
        )
        first_page = ElementTree.fromstring("""
            <rsp><photos pages="2" total="3">
                <photo id="10" owner="owner-id" media="photo" datetaken="2025-01-01"
                       url_o="https://example.com/preview.jpg"/>
                <photo id="11" owner="other" media="photo" datetaken="2025-01-01"
                       url_o="https://example.com/other.jpg"/>
            </photos></rsp>
        """)
        last_page = ElementTree.fromstring("""
            <rsp><photos pages="2" total="3">
                <photo id="12" owner="owner-id" media="video" datetaken="2025-01-01"/>
            </photos></rsp>
        """)
        primary.favorites_getList.side_effect = [first_page, last_page, first_page, last_page]
        signed_photo = 'https://example.com/original.png?signature=example'
        signed_video = 'https://example.com/original.mov?signature=example'
        sizes = {
            '10': f'<size label="Original" source="{signed_photo}"/>',
            '12': f'<size label="Video Original" source="{signed_video}"/>',
        }
        owner.photos_getSizes.side_effect = lambda photo_id: ElementTree.fromstring(
            f'<rsp><sizes><size label="Large" source="https://example.com/large.jpg"/>'
            f'{sizes[photo_id]}</sizes></rsp>'
        )
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "faves"
            errors = Path(directory) / "errors.txt"
            old_errors = Path(directory) / "retry.txt"
            base_args = ["flickrbackup.py", "--favorites", "--single-threaded", "--retry", "0",
                         "--owner-token-cache", f"uploader={directory}", "--error-file", str(errors)]
            with patch("flickrbackup.load_api_credentials", return_value=("key", "secret", "test")), \
                    patch("flickrbackup.flickrapi.FlickrAPI", return_value=owner) as factory, \
                    patch.object(FlickrBackup, "retrieve_flickr_token", return_value=(primary, "me")), \
                    patch.object(FlickrBackup, "download_photo") as download:
                download.side_effect = [None, None, ConnectionError("network down")]
                with patch("sys.argv", [*base_args, "--from", "2025-01-01", str(dest)]):
                    with self.assertRaises(SystemExit) as result:
                        main()
                self.assertEqual(result.exception.code, 2)
                self.assertEqual(errors.read_text().splitlines(), ["12"])
                self.assertFalse((dest / ".stamp").exists())
                self.assertEqual(
                    [(call.args[0].id, call.args[0].url, call.args[0].original_format)
                     for call in download.call_args_list],
                    [("10", signed_photo, "png"), ("11", "https://example.com/other.jpg", "jpg"),
                     ("12", signed_video, "jpg")],
                )
                factory.assert_called_once_with("key", "secret", token_cache_location=directory)

                old_errors.write_text(errors.read_text() + "99\n")
                download.reset_mock(side_effect=True)
                with patch("sys.argv", [*base_args, "--download", str(old_errors), str(dest)]):
                    with self.assertRaises(SystemExit) as result:
                        main()
                self.assertEqual(result.exception.code, 2)
                self.assertEqual(errors.read_text().splitlines(), ["12", "99"])
                download.assert_called_once()
                self.assertEqual(download.call_args.args[0].url, signed_video)

        self.assertEqual([call.kwargs["photo_id"] for call in owner.photos_getSizes.call_args_list],
                         ["10", "12", "12"])
        self.assertEqual([call.kwargs["page"] for call in primary.favorites_getList.call_args_list],
                         [1, 2, 1, 2])
        self.assertNotIn("min_fave_date", primary.favorites_getList.call_args.kwargs)
        owner.favorites_getList.assert_not_called()
        primary.photos_getSizes.assert_not_called()
        primary.photos_getInfo.assert_not_called()

    def test_owner_cache_must_match_the_named_account(self):
        owner = Mock()
        owner.test.login.return_value = ElementTree.fromstring(
            '<rsp><user id="other-id"><username>different-account</username></user></rsp>'
        )
        with tempfile.TemporaryDirectory() as directory, \
                patch("flickrbackup.flickrapi.FlickrAPI", return_value=owner):
            with self.assertRaisesRegex(ValueError, "belongs to different-account, not uploader"):
                load_owner_clients("key", "secret", [("uploader", directory)])
        owner.get_request_token.assert_not_called()

    def test_owner_lookup_does_not_substitute_a_smaller_copy(self):
        primary = Mock()
        owner = Mock()
        primary.favorites_getList.return_value = ElementTree.fromstring("""
            <rsp><photos pages="1" total="1">
                <photo id="10" owner="owner-id" media="photo" datetaken="2025-01-01"
                       url_o="https://example.com/unsigned_o.jpg"/>
            </photos></rsp>
        """)
        owner.photos_getSizes.return_value = ElementTree.fromstring("""
            <rsp><sizes><size label="Large" source="https://example.com/large.jpg"/></sizes></rsp>
        """)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(FlickrBackup, "retrieve_flickr_token", return_value=(primary, "me")), \
                patch.object(FlickrBackup, "download_photo") as download:
            errors = Path(directory) / "errors.txt"
            backup = FlickrBackup(directory, favorites=True, threaded=False, threadpoolsize=1,
                                  owner_clients={"owner-id": owner})
            self.assertFalse(backup.run("2025-01-01", errors))
            self.assertEqual(errors.read_text().splitlines(), ["10"])
        download.assert_not_called()

    def test_unavailable_favorites_do_not_abort_or_advance_checkpoint(self):
        api = Mock()
        api.favorites_getList.return_value = ElementTree.fromstring("""
            <rsp><photos pages="1" total="4">
                <photo id="1" owner="other" media="video"/>
                <photo id="2" owner="other" media="photo" originalsecret="not-a-url"/>
                <photo id="3" owner="other" media="photo" datetaken="2025-01-01"
                       url_o="https://live.staticflickr.com/example.jpg"/>
                <photo id="4" owner="me" media="video" datetaken="2025-01-01" tags="">
                    <description/>
                </photo>
            </photos></rsp>
        """)
        api.photos_getSizes.side_effect = [
            FlickrError("This API key can only access the calling user's own photos", code=3),
            ElementTree.fromstring("""
                <rsp><sizes><size label="Video Original"
                    source="https://live.staticflickr.com/example.mov"/></sizes></rsp>
            """),
        ]

        with tempfile.TemporaryDirectory() as destination:
            stamp = Path(destination) / ".stamp"
            stamp.write_text("2025-01-01")
            errors = Path(destination) / "errors.txt"
            args = ["flickrbackup.py", "--favorites", "--single-threaded",
                    "--error-file", str(errors), destination]
            with patch("sys.argv", args), \
                    patch("flickrbackup.load_api_credentials", return_value=("key", "secret", "test")), \
                    patch.object(FlickrBackup, "retrieve_flickr_token", return_value=(api, "me")), \
                    patch.object(FlickrBackup, "download_photo") as download:
                with self.assertRaises(SystemExit) as result:
                    main()

            self.assertEqual(result.exception.code, 2)
            self.assertEqual(stamp.read_text(), "2025-01-01")
            self.assertEqual(errors.read_text().splitlines(), ["1", "2"])
            self.assertEqual(
                [(call.args[0].id, call.args[0].url) for call in download.call_args_list],
                [
                    ("3", "https://live.staticflickr.com/example.jpg"),
                    ("4", "https://live.staticflickr.com/example.mov"),
                ],
            )
            self.assertEqual(
                [call.kwargs["photo_id"] for call in api.photos_getSizes.call_args_list],
                ["1", "4"],
            )

    def test_unrelated_flickr_error_is_not_treated_as_an_ownership_failure(self):
        api = Mock()
        api.favorites_getList.return_value = ElementTree.fromstring("""
            <rsp><photos pages="1" total="1">
                <photo id="1" owner="other" media="video"/>
            </photos></rsp>
        """)
        error = FlickrError("Service currently unavailable", code=105)
        api.photos_getSizes.side_effect = error

        with tempfile.TemporaryDirectory() as destination, \
                patch.object(FlickrBackup, "retrieve_flickr_token", return_value=(api, "me")):
            backup = FlickrBackup(destination, favorites=True, threaded=False, threadpoolsize=1)
            with self.assertRaises(FlickrError) as result:
                backup.run("2025-01-01")

        self.assertIs(result.exception, error)
