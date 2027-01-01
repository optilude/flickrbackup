#!/usr/bin/env python3
# requires flickrapi, threadpool, requests, selenium (for web session capture)
# Based on http://nathanvangheem.com/scripts/migrateflickrtopicasanokeyresize.py

import os
import os.path
from pathlib import Path
import re
import shutil
import datetime
import dateutil.parser
import argparse
import requests
import flickrapi
import flickrapi.exceptions
import threadpool
import threading
import sys
import logging
import tempfile
import json
import csv
import configparser
from urllib.parse import urlsplit


FLICKR_API_KEY = "39b564af2057a7d014875e4939a292db"
FLICKR_API_SECRET = "32cb192e3b9c43e6"

DEFAULT_CONFIG_PATH = os.path.join('~', '.flickr', 'flickrbackup.ini')

METADATA_EXTENSION = 'txt'
STAMP_FILENAME = '.stamp'
PHOTO_EXTRAS = "description,url_o,media,original_format,date_upload,date_taken,tags,machine_tags"

dirlock = threading.RLock()

logger = logging.getLogger('flickrbackup')

# Configure default logging format - keep root logger at INFO to avoid debug spam from libraries
logging.basicConfig(
    format='%(message)s',
    level=logging.INFO
)

# Prevent our logger from propagating to avoid duplicate messages
logger.propagate = False

# Suppress noisy logging from flickrapi
logging.getLogger('flickrapi').setLevel(logging.WARNING)

# TODO: Some video download links redirect to the CDN with a signed request but respond with a 404 Not Found
# - It's unclear why this happens to some but not all videos
# - The same base URLs (pre-redirect) seem to work in the browser when authenticated
# - Need to test with a larger set of images and videos

class Photo(object):

    def __init__(self,
        id,
        url,
        media='photo',
        original_format='jpg',
        title=None,
        description=None,
        date_taken=None,
        is_public=None,
        is_friend=None,
        is_family=None,
        tags=None,
        flickr_usernsid=None,
    ):
        self.id = id
        self.url = url
        self.media = media
        self.original_format = original_format
        self.title = title
        self.description = description
        self.date_taken = date_taken
        self.is_public = is_public
        self.is_friend = is_friend
        self.is_family = is_family
        self.tags = tags
        self.flickr_usernsid = flickr_usernsid

    @classmethod
    def fromInfo(cls, info, sizes, flickr_usernsid):
        return Photo(
                id=info.get('id'),
                url=cls.findOriginalImageURL(info, sizes, flickr_usernsid),
                media=info.get('media'),
                original_format=info.get('originalformat') or "jpg",
                title=info.find('title').text,
                description=info.find('description').text,
                date_taken=info.find('dates').get('taken'),
                is_public=info.find('visibility').get('ispublic') == '1',
                is_friend=info.find('visibility').get('isfriend') == '1',
                is_family=info.find('visibility').get('isfamily') == '1',
                tags=[t.text for t in info.find('tags').findall('tag')],
                flickr_usernsid=flickr_usernsid,
            )

    @classmethod
    def fromSearchResult(cls, info, sizes, flickr_usernsid=None, *, original_url=None):
        original_format = info.get('originalformat') or "jpg"
        if original_url and info.get('media') != 'video':
            original_format = Path(urlsplit(original_url).path).suffix.lstrip('.') or original_format
        return Photo(
                id=info.get('id'),
                url=original_url or cls.findOriginalImageURL(info, sizes, flickr_usernsid),
                media=info.get('media', 'photo'),
                original_format=original_format,
                title=info.get('title'),
                description=info.findtext('description') or None,
                date_taken=info.get('datetaken'),
                is_public=info.get('ispublic') == '1',
                is_friend=info.get('isfriend') == '1',
                is_family=info.get('isfamily') == '1',
                tags=info.get('tags', '').split(' '),
                flickr_usernsid=info.get('owner') or flickr_usernsid,
            )

    @classmethod
    def findOriginalImageURL(cls, info, sizes, flickr_usernsid):
        """Find the URL of the original image for downloading
        """

        media = info.get('media', 'photo')
        url = None

        if media == 'video':
            for size in sizes.findall('size'):
                if size.get('label') == 'Video Original':
                    url = size.get('source')
            if url is None:
                url = f"http://www.flickr.com/photos/{flickr_usernsid}/{info.get('id')}/play/orig/{info.get('originalsecret')}"
        else:
            url = info.get('url_o') or f"http://farm{info.get('farm')}.staticflickr.com/{info.get('server')}/{info.get('id')}_{info.get('originalsecret')}_o.{info.get('originalformat') or 'jpg'}"

        return url


def find_missing_files(directory, output_file, verbose=False):
    """Search for metadata files that are missing their corresponding media files.
    Writes results to a CSV file.
    
    Args:
        directory: Base directory to search for missing files
        output_file: Path to CSV file to write results to
        verbose: Whether to output verbose logging
    """
    missing_files = []
    
    # Walk through directory
    for root, _, files in os.walk(directory):
        for file in files:
            if file.endswith(f".{METADATA_EXTENSION}"):
                metadata_path = os.path.join(root, file)
                media_path = metadata_path[:-len(f".{METADATA_EXTENSION}")]
                
                if not os.path.exists(media_path):
                    # Parse metadata file to get id and url
                    config = configparser.ConfigParser(interpolation=None)
                    try:
                        config.read(metadata_path, encoding='utf-8')
                        if 'Information' in config:
                            photo_id = config['Information'].get('id', '')
                            photo_url = config['Information'].get('url', '')
                            missing_files.append([photo_id, photo_url, root])
                    except Exception as e:
                        logger.warning(f"Could not parse metadata file {metadata_path}: {str(e)}")
    
    # Write CSV file
    with open(output_file, 'w', newline='', encoding='utf-8') as f:
        writer = csv.writer(f)
        writer.writerow(['Photo ID', 'URL', 'Directory'])
        writer.writerows(missing_files)
    
    logger.info(f"Found {len(missing_files)} missing files. Results written to {output_file}")
    return True


def obtain_web_session(output_file, browser='chrome', verbose=False):
    """Launch a browser to get authenticated Flickr session data.
    Waits for user to log in manually, then saves the session data.
    
    Args:
        output_file: Path to file where session data will be saved
        browser: Browser to use ('chrome' or 'firefox')
        verbose: Whether to output verbose logging
    """

    from selenium import webdriver

    # Initialize the web driver
    options = None
    driver = None
    
    if browser == 'firefox':
        options = webdriver.FirefoxOptions()
        driver = webdriver.Firefox(options=options)
    else:
        options = webdriver.ChromeOptions()
        driver = webdriver.Chrome(options=options)
    
    try:
        # Go to Flickr login page
        driver.get('https://www.flickr.com/signin')
        logger.info("Browser opened. Please log in to Flickr and then press Enter in this console to continue...")
        input()

        # Get all cookies and local storage
        cookies = driver.get_cookies()
        local_storage = driver.execute_script("return Object.assign({}, window.localStorage);")
        
        # Save session data
        session_data = {
            'cookies': cookies,
            'localStorage': local_storage,
            'url': driver.current_url
        }
        
        with open(output_file, 'w') as f:
            json.dump(session_data, f, indent=2)
        
        logger.info(f"Session data saved to {output_file}")
        return True
        
    finally:
        driver.quit()


class FlickrBackup(object):

    def __init__(self, destination, store_once=False, keep_existing=False, favorites=False, retry=1, verbose=False, token_cache=None, web_session=None, threaded=True, threadpoolsize=7, api_key=FLICKR_API_KEY, api_secret=FLICKR_API_SECRET, owner_clients=None, *, username=None, owner_web_sessions=None):
        self.destination = destination
        self.api_key = api_key
        self.api_secret = api_secret
        self.store_once = store_once
        self.keep_existing = keep_existing
        self.favorites = favorites
        self.max_retries = retry
        self.verbose = verbose
        self.threadpoolsize = threadpoolsize
        self.token_cache = token_cache
        self.threaded = threaded
        self.web_session = web_session
        self.owner_clients = owner_clients or {}
        self.username = username
        self.owner_web_sessions = owner_web_sessions or {}

        # Initialise connection to Flickr
        self.flickr_api, self.flickr_usernsid = self.retrieve_flickr_token()

    # Operations

    def download_photo(self, photo):
        """Download a single Photo
        """

        def download_callback(count, blocksize, totalsize):
            if not self.verbose:
                return

            download_stat_print = set((0.0, .25, .5, 1.0))
            downloaded = float(count * blocksize)
            res = int((downloaded / totalsize) * 100.0)

            for st in download_stat_print:
                dl = totalsize * st
                diff = downloaded - dl
                if diff >= -(blocksize / 2) and diff <= (blocksize / 2):
                    downloaded_so_far = float(count * blocksize) / 1024.0 / 1024.0
                    total_size_in_mb = float(totalsize) / 1024.0 / 1024.0
                    print(f"Photo: {photo.title} --- {res}% - {downloaded_so_far:.1f}/{total_size_in_mb:.1f}mb")

        dirname = self.destination
        photo_sets = []

        if photo.media == 'video':
            # XXX: There doesn't seem to be a way to discover original file extension (?)
            filename = photo.id + ".mov"
        else:
            filename = photo.id + "." + photo.original_format

        if not self.favorites:
            # Create a photo set directory from the first set the photo is a member of
            photo_sets = self.get_photo_sets(photo)
            if len(photo_sets) > 0:
                dirname = self.get_set_directory(photo_sets[0])

        dirname = self.get_date_directory(dirname, photo)

        # Download
        logger.debug(f'Processing photo "{photo.title}" at url "{photo.url}"')

        filepath = os.path.join(dirname, filename)

        download_404 = False
        if self.keep_existing and os.path.exists(filepath):
            logger.debug('Image "%s" at %s already exists.', photo.title, filepath)
        else:
            tmp_fd, tmp_filename = tempfile.mkstemp()
            try:
                # Set up session with cookies if available
                session = requests.Session()
                web_session = self.owner_web_sessions.get(photo.flickr_usernsid, self.web_session)
                if web_session:
                    for cookie in web_session.get('cookies', []):
                        domain = cookie['domain'].lstrip('.').lower()
                        if domain in ('flickr.com', 'staticflickr.com') or domain.endswith(('.flickr.com', '.staticflickr.com')):
                            session.cookies.set(
                                cookie['name'], 
                                cookie['value'], 
                                domain=cookie['domain'],
                                path=cookie.get('path', '/')
                            )
                
                # Download file with progress callback if verbose
                response = session.get(photo.url, stream=True)
                response.raise_for_status()
                
                os.close(tmp_fd)
                with open(tmp_filename, 'wb') as f:
                    downloaded = 0
                    total_size = int(response.headers.get('content-length', 0))
                    
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)
                            
                            # Call progress callback if verbose
                            if self.verbose and total_size > 0:
                                download_callback(downloaded // 8192, 8192, total_size)
                
                shutil.move(tmp_filename, filepath)
                logger.debug(f'Download of "{photo.title}" at {photo.url} to {filepath} finished')
            except requests.exceptions.HTTPError as e:
                if tmp_fd is not None:
                    try:
                        os.close(tmp_fd)
                    except:
                        pass
                if os.path.exists(tmp_filename):
                    os.unlink(tmp_filename)
                if e.response.status_code == 404:
                    # For 404 errors, just set the flag and continue
                    download_404 = True
                else:
                    raise
            except Exception:
                if tmp_fd is not None:
                    try:
                        os.close(tmp_fd)
                    except:
                        pass
                if os.path.exists(tmp_filename):
                    os.unlink(tmp_filename)
                raise
            
            # Write metadata for both successful downloads and 404s
            self.write_metadata(filepath, photo)

        # Copy to additional set directories
        if not self.store_once and not self.favorites:
            metadata_exists = os.path.exists(filepath + "." + METADATA_EXTENSION)
            image_exists = os.path.exists(filepath)
            
            for photo_set in photo_sets[1:]:
                copy_dirname = self.get_set_directory(photo_set)
                copy_dirname = self.get_date_directory(copy_dirname, photo)
                copy_filepath = os.path.join(copy_dirname, filename)

                if self.keep_existing and os.path.exists(copy_filepath):
                    logger.debug('Image "%s" at %s already exists.', photo.title, filepath)
                elif filepath != copy_filepath:
                    if image_exists:
                        shutil.copyfile(filepath, copy_filepath)
                    if metadata_exists:
                        shutil.copyfile(filepath + "." + METADATA_EXTENSION, copy_filepath + "." + METADATA_EXTENSION)
                    logger.debug(f'Photo "{photo.title}" metadata{" and image" if image_exists else ""} copied to {copy_filepath}')

        # Give visual feedback in the console, but don't log
        if not self.verbose:
            print(photo.id)

        if download_404:
            raise requests.exceptions.HTTPError(f"404 Not Found: {photo.url}")

        return True

    def _iter_photo_results(self, min_date=None, *, log_total=False):
        page = 1
        if self.favorites:
            list_items = self.flickr_api.favorites_getList
            filters = {} if min_date is None else {
                'min_fave_date': int(dateutil.parser.parse(min_date).timestamp()),
            }
        else:
            list_items = self.flickr_api.photos_recentlyUpdated
            filters = {'min_date': min_date}

        while True:
            photos = list_items(extras=PHOTO_EXTRAS, per_page=500, page=page, **filters).find('photos')
            if log_total and page == 1:
                logger.info("Processing %s photos", photos.get('total'))
            yield from photos.findall('photo')
            if page >= int(photos.get('pages')):
                return
            page += 1

    def _favorite_photo(self, item):
        photo_id = item.get('id')
        owner = item.get('owner')
        is_video = item.get('media') == 'video'
        original_url = None if is_video else item.get('url_o')
        owner_api = self.owner_clients.get(owner)
        if owner_api is None and owner == self.flickr_usernsid and not original_url:
            owner_api = self.flickr_api

        if owner_api is not None or is_video:
            api = self.flickr_api if owner_api is None else owner_api
            label = 'Video Original' if is_video else 'Original'
            original_url = None
            try:
                sizes = api.photos_getSizes(photo_id=photo_id)
            except flickrapi.exceptions.FlickrError as e:
                if e.code not in (1, 2, 3):
                    raise
                logger.warning("Favorite %s: sizes lookup failed: %s", photo_id, e)
            else:
                for size in sizes.findall('sizes/size'):
                    if size.get('label') == label and size.get('source'):
                        original_url = size.get('source')
                        break

        if not original_url:
            logger.warning("Favorite %s: Flickr did not provide an original download URL", photo_id)
            return None
        return Photo.fromSearchResult(item, None, flickr_usernsid=owner, original_url=original_url)

    def _download_favorites(self, items, error_file, pending_ids=None):
        items_with_errors = []
        unavailable_ids = []
        thread_pool = threadpool.ThreadPool(self.threadpoolsize)

        for item in items:
            photo_id = item.get('id')
            if pending_ids is not None:
                if photo_id not in pending_ids:
                    continue
                pending_ids.remove(photo_id)
            photo = self._favorite_photo(item)
            if photo is None:
                unavailable_ids.append(photo_id)
            else:
                self._queue_download(photo, items_with_errors, thread_pool)
            if pending_ids is not None and not pending_ids:
                break

        thread_pool.wait()

        if pending_ids:
            logger.warning("IDs not found in the current favorites list: %s", ' '.join(sorted(pending_ids)))
            unavailable_ids.extend(sorted(pending_ids))

        success = True
        if items_with_errors:
            logger.warning("%d items could not be downloaded. Retrying %d times.", len(items_with_errors), self.max_retries)
            success = self.retry(items_with_errors, error_file=error_file)

        if unavailable_ids:
            logger.error("%d requested favorites could not be resolved to an original download.",
                         len(unavailable_ids))
            self._write_error_ids(unavailable_ids, error_file)
            success = False

        return success

    def _queue_download(self, photo, items_with_errors, thread_pool):
        if self.threaded:
            thread_pool.putRequest(threadpool.WorkRequest(
                self._initiate_download, [photo, items_with_errors], {}
            ))
        else:
            self._initiate_download(photo, items_with_errors)

    def run(self, min_date, error_file=None):
        """Run a backup of photos uploaded or updated (favorites: faved) since min_date."""
        Path(self.destination).mkdir(exist_ok=True)
        items = self._iter_photo_results(min_date, log_total=True)
        if self.favorites:
            return self._download_favorites(items, error_file)

        items_with_errors = []
        thread_pool = threadpool.ThreadPool(self.threadpoolsize)
        for item in items:
            sizes = self.flickr_api.photos_getSizes(photo_id=item.get('id'))
            photo = Photo.fromSearchResult(item, sizes, flickr_usernsid=self.flickr_usernsid)
            self._queue_download(photo, items_with_errors, thread_pool)
        thread_pool.wait()
        if items_with_errors:
            logger.warning("%d items could not be downloaded. Retrying %d times.", len(items_with_errors), self.max_retries)
            return self.retry(items_with_errors, error_file=error_file)
        return True

    def download(self, ids, error_file=None):
        """Download photos with the given ids
        """

        dest_path = Path(self.destination)
        dest_path.mkdir(exist_ok=True)

        if self.favorites and self.owner_clients:
            return not ids or self._download_favorites(self._iter_photo_results(), error_file, set(ids))

        items_with_errors = []
        thread_pool = threadpool.ThreadPool(self.threadpoolsize)

        logger.info("Processing %d photos", len(ids))

        for id in ids:
            item = None

            try:
                item = self.flickr_api.photos_getInfo(photo_id=id)
                sizes = self.flickr_api.photos_getSizes(photo_id=id)
            except:
                logger.exception("An unexpected error occurred getting info for photo id %s", id)
                items_with_errors.append((id, None,))
                continue
            
            photo = Photo.fromInfo(item.find('photo'), sizes.find('sizes'), flickr_usernsid=self.flickr_usernsid)

            self._queue_download(photo, items_with_errors, thread_pool)

        thread_pool.wait()

        if items_with_errors:
            if self.verbose:
                logger.warning("%d items could not be downloaded. Retrying %d times", len(items_with_errors), self.max_retries)
            return self.retry(items_with_errors, error_file=error_file)

        return True

    # Helpers

    def retrieve_flickr_token(self):
        flickr_api = flickrapi.FlickrAPI(self.api_key, self.api_secret, token_cache_location=self.token_cache)
        login = None

        # Make sure the token is still valid if we have one
        if flickr_api.token_cache.token:
            try:
                login = flickr_api.test.login()
            except flickrapi.exceptions.FlickrError as e:
                if e.code != 98:
                    raise
                logger.warning("Cached Flickr login is invalid; reauthorization is required")
                flickr_api.flickr_oauth.token = None
                del flickr_api.token_cache.token

        # Get a new token via the user if we don't have one
        if not flickr_api.token_cache.token:
            flickr_api.get_request_token(oauth_callback='oob')  
            authorize_url = flickr_api.auth_url(perms='read')

            print(f"No token found. You must visit this URL and get the verifier code: {authorize_url}")
            verifier = input('Enter code: ')
            flickr_api.get_access_token(verifier)

        # Return token information
        if self.username is not None:
            if login is None:
                login = flickr_api.test.login()
            flickr_usernsid = verify_login(login, self.username, self.token_cache)
        else:
            flickr_usernsid = flickr_api.token_cache.token.user_nsid
        return (flickr_api, flickr_usernsid)

    def get_photo_sets(self, photo):
        return self.flickr_api.photos_getAllContexts(photo_id=photo.id).findall('set')

    def normalize_filename(self, filename):
        # Take a rather liberal approach to what's an allowable filename
        return re.sub(r'[^\w\-_\. \?\'!]', '_', filename)
        #return filename.replace(os.path.sep, '').encode('ascii', 'xmlcharrefreplace').decode('ascii')

    def get_set_directory(self, set_info):
        dirname = Path(self.destination) / self.normalize_filename(set_info.get('title'))
        with dirlock:
            if not dirname.exists():
                logger.debug(f"Creating directory {dirname}")
            dirname.mkdir(exist_ok=True)
        return str(dirname)

    def get_date_directory(self, parent, photo):
        date_taken = photo.date_taken.split(' ')[0]
        year, month, day = date_taken.split('-')
        dirname = Path(parent) / year / month / day
        with dirlock:
            dirname.mkdir(parents=True, exist_ok=True)
        return str(dirname)

    def write_metadata(self, photo_filepath, photo):
        filename = f"{photo_filepath}.{METADATA_EXTENSION}"
        with open(filename, 'w', encoding='utf-8') as f:
            print("[Information]", file=f)
            print(f"id = {photo.id}", file=f)
            print(f"title = {photo.title}", file=f)
            print(f"description = {photo.description or ''}", file=f)
            print(f"public = {'yes' if photo.is_public else 'no'}", file=f)
            print(f"friends = {'yes' if photo.is_friend else 'no'}", file=f)
            print(f"family = {'yes' if photo.is_family else 'no'}", file=f)
            print(f"taken = {photo.date_taken}", file=f)
            print(f"tags = {' '.join(photo.tags)}", file=f)
            print(f"url = {photo.url}", file=f)

    def retry(self, items_with_errors, error_file=None):
        retry_count = 0
        while retry_count < self.max_retries:
            # Retry, this time without threading
            retry_count += 1

            still_in_error = []
            for id, photo in items_with_errors:
                if photo is not None:
                    # Photo object exists, retry download
                    self._initiate_download(photo, still_in_error)
                else:
                    # Photo object is None, retry fetching photo info first
                    try:
                        item = self.flickr_api.photos_getInfo(photo_id=id)
                        sizes = self.flickr_api.photos_getSizes(photo_id=id)
                        photo = Photo.fromInfo(item.find('photo'), sizes.find('sizes'), flickr_usernsid=self.flickr_usernsid)
                        self._initiate_download(photo, still_in_error)
                    except Exception:
                        logger.exception("An unexpected error occurred getting info for photo id %s during retry", id)
                        still_in_error.append((id, None))
            
            items_with_errors = still_in_error

            if not items_with_errors:
                break

        if items_with_errors:
            logger.error(
                "Download of the following items did not succeed, even after %d retries: %s",
                self.max_retries,
                ' '.join([str(id) for id, _ in items_with_errors])
            )
            self._write_error_ids((id for id, _ in items_with_errors), error_file)

            return False

        return True

    def _write_error_ids(self, ids, error_file):
        if error_file:
            with open(error_file, 'a') as ef:
                for id in ids:
                    print(id, file=ef)

    def _initiate_download(self, photo, items_with_errors):
        """Helper method to handle threaded downloads of photos.
        
        Args:
            photo: Photo object to download
            items_with_errors: List to append errors to
        """
        try:
            self.download_photo(photo)
        except requests.exceptions.HTTPError as e:
            if "404" in str(e):
                logger.warning(f"Photo {photo.title} ({photo.id}) not found at {photo.url}. Normally this means Flickr will not allow it to be downloaded. The metadata file ({photo.id}.{METADATA_EXTENSION}) has been written and contains a record of the URL")
            else:
                logger.exception(f"An unexpected HTTP error occurred downloading {photo.title} ({photo.id}) from {photo.url}")
            items_with_errors.append((photo.id, photo,))
        except Exception:
            logger.exception("An unexpected error occurred downloading %s (%s)", photo.title, photo.id)
            items_with_errors.append((photo.id, photo,))

#
# CLI
#

def load_config(config_path):
    path = Path(config_path or DEFAULT_CONFIG_PATH).expanduser()
    config = configparser.ConfigParser()
    config.optionxform = str.casefold
    try:
        with path.open(encoding='utf-8') as file:
            config.read_file(file)
    except FileNotFoundError:
        if config_path is not None:
            raise ValueError(f"Config file {path} does not exist") from None
    except (configparser.Error, UnicodeError) as e:
        raise ValueError(f"Invalid configuration in {path}: {type(e).__name__}") from None
    return config, path


def account_paths(config, config_path, section):
    paths = {}
    if config.has_section(section):
        for username, value in config.items(section, raw=True):
            if not value.strip():
                raise ValueError(f"Missing path for {username} in [{section}] in {config_path}")
            paths[username] = str(config_path.parent / Path(value).expanduser())
    return paths


def load_api_credentials(config, config_path):
    """Resolve the Flickr API key and secret.

    Precedence: environment variables (FLICKR_API_KEY / FLICKR_API_SECRET),
    then the ``[flickr]`` section of the config file, then the built-in defaults.
    Key and secret are always taken from the same source.
    """
    env_key = os.environ.get('FLICKR_API_KEY', '').strip()
    env_secret = os.environ.get('FLICKR_API_SECRET', '').strip()
    if env_key or env_secret:
        if not (env_key and env_secret):
            raise ValueError("Both FLICKR_API_KEY and FLICKR_API_SECRET environment variables must be set")
        return env_key, env_secret, 'environment'

    try:
        key = config.get('flickr', 'api_key', fallback='').strip()
        secret = config.get('flickr', 'api_secret', fallback='').strip()
    except configparser.InterpolationError:
        raise ValueError(f"Invalid interpolation in the [flickr] section of {config_path}") from None
    if key or secret:
        if not (key and secret):
            raise ValueError(f"Both api_key and api_secret must be set in the [flickr] section of {config_path}")
        return key, secret, str(config_path)

    return FLICKR_API_KEY, FLICKR_API_SECRET, 'built-in defaults'


def parse_owner_token_cache(value):
    account, _, directory = value.partition('=')
    if not account.strip() or not directory.strip():
        raise argparse.ArgumentTypeError("expected ACCOUNT=DIRECTORY")
    return account.strip(), os.path.expanduser(directory)


def verify_login(login, account, directory):
    user = login.find('user')
    username = user.findtext('username') if user is not None else None
    nsid = user.get('id') if user is not None else None
    if not username or not nsid:
        raise ValueError(f"Flickr did not identify the account for the OAuth token in {directory}")
    if username.casefold() != account.casefold():
        raise ValueError(f"OAuth token in {directory} belongs to {username}, not {account}")
    return nsid


def load_web_session(path):
    try:
        with open(path, encoding='utf-8') as file:
            session = json.load(file)
    except (OSError, ValueError) as e:
        raise ValueError(f"Could not load web session from {path}: {e}") from e
    if not isinstance(session, dict) or not isinstance(session.get('cookies'), list):
        raise ValueError(f"Web session {path} must contain a cookies list")
    for cookie in session['cookies']:
        if not isinstance(cookie, dict) or not all(
                isinstance(cookie.get(key), str) for key in ('name', 'value', 'domain')):
            raise ValueError(f"Invalid cookie in web session {path}")
    logger.info("Loaded web session from %s", path)
    return session


def load_owner_clients(api_key, api_secret, owner_token_caches, web_session_paths=None):
    clients = {}
    sessions = {}
    for account, directory in owner_token_caches:
        if not Path(directory).is_dir():
            raise ValueError(f"Owner token cache for {account} is not a directory: {directory}")
        api = flickrapi.FlickrAPI(api_key, api_secret, token_cache_location=directory)
        if not api.token_cache.token:
            raise ValueError(f"No cached token for {account} in {directory}; authorize with --token-cache first")

        try:
            login = api.test.login()
        except flickrapi.exceptions.FlickrError as e:
            raise ValueError(f"Could not verify owner token for {account} in {directory}: {e}") from e
        nsid = verify_login(login, account, directory)
        if nsid in clients:
            raise ValueError(f"Multiple owner token caches supplied for {account}")
        clients[nsid] = api
        if web_session_paths and account.casefold() in web_session_paths:
            sessions[nsid] = load_web_session(web_session_paths[account.casefold()])
    return clients, sessions


def configure_backup(arguments: argparse.Namespace, destination: str) -> FlickrBackup:
    config, config_path = load_config(arguments.config)
    api_key, api_secret, api_source = load_api_credentials(config, config_path)
    logger.debug("Using Flickr API credentials from %s", api_source)

    username = arguments.username.casefold() if arguments.username is not None else None
    use_account_paths = username is not None or arguments.favorites
    token_paths = account_paths(config, config_path, 'token-caches') if use_account_paths else {}
    session_paths = account_paths(config, config_path, 'web-sessions') if use_account_paths else {}
    token_cache = token_paths.get(username) if username is not None else None
    if arguments.token_cache:
        token_cache = os.path.expanduser(arguments.token_cache)
    if username is not None and not token_cache:
        raise ValueError(f"No token cache for {arguments.username}; set one in [token-caches] or with --token-cache")
    session_path = session_paths.get(username) if username is not None else None
    if arguments.web_session:
        session_path = os.path.expanduser(arguments.web_session)
    web_session = load_web_session(session_path) if session_path else None

    owner_caches = {}
    if arguments.favorites:
        primary_path = Path(token_cache or '~/.flickr').expanduser().resolve()
        owner_caches = {account: path for account, path in token_paths.items()
                        if username is not None or Path(path).resolve() != primary_path}
        cli_owner_caches = {}
        for account, path in arguments.owner_token_cache:
            account_key = account.casefold()
            if account_key == username:
                raise ValueError(f"Use --token-cache to override the primary token cache for {account}")
            if account_key in cli_owner_caches:
                raise ValueError(f"Multiple --owner-token-cache values supplied for {account}")
            cli_owner_caches[account_key] = path
        if username is not None:
            owner_caches.pop(username, None)
        owner_caches.update(cli_owner_caches)
    owner_clients, owner_web_sessions = load_owner_clients(api_key, api_secret, owner_caches.items(), session_paths)

    return FlickrBackup(
        destination,
        store_once=arguments.favorites or arguments.store_once,
        keep_existing=arguments.keep_existing,
        favorites=arguments.favorites,
        retry=arguments.retry,
        verbose=arguments.verbose,
        token_cache=token_cache,
        web_session=web_session,
        threaded=arguments.threaded,
        api_key=api_key,
        api_secret=api_secret,
        owner_clients=owner_clients,
        username=arguments.username,
        owner_web_sessions=owner_web_sessions,
    )


def main():
    # Process command line arguments
    parser = argparse.ArgumentParser(description='Incremental Flickr backup')
    
    # Create mutually exclusive group for operation mode
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument('-d', '--download', metavar='FILE',
                           help='Attempt to download the photos with the ids in the given file, one per line (usually saved by the --error-file option). Can be combined with --favorites to preserve favorites behavior.')
    mode_group.add_argument('--find-missing', metavar='FILE',
                           help='Search for metadata files without corresponding media files and write results to the specified CSV file')
    mode_group.add_argument('--obtain-web-session', metavar='FILE',
                           help='Launch a browser to obtain authenticated Flickr session data. Wait for manual login, then save session data to the specified file')
    mode_group.add_argument('-f', '--from', dest='from_date',
                            help='Start date (YYYY-MM-DD) for backup. If not specified, uses the last backup date stored in .stamp file in the destination directory')

    parser.add_argument('--favorites', action='store_true',
                       help='Download favorites instead of own photos. Requires --from when used alone and no previous backup timestamp exists. When combined with --download, implies --store-once and does not organise photos into folders based on sets.')

    parser.add_argument('-o', '--store-once', action='store_true', help='Only store photos once, even if they appear in multiple sets')
    parser.add_argument('-k', '--keep-existing', action='store_true', help='Keep existing photos (default is to replace in case they have changed)')
    parser.add_argument('-r', '--retry', type=int, default=1, help='Retry download of failed images N times (default is to retry once)')
    
    parser.add_argument('-e', '--error-file', help='Append ids of erroneous items to this file, to allow retry later')
    parser.add_argument('-l', '--log-file', help='Log warnings and errors to the given file')
    parser.add_argument('-v', '--verbose', action='store_true', help='Log progress information')
    
    parser.add_argument('--token-cache', dest='token_cache', help="Path to a directory where the login token data will be stored. Must be secure. Defaults to ~/.flickr")
    parser.add_argument('--username', help='Select the primary Flickr account and its configured token cache and web session')
    parser.add_argument('--owner-token-cache', action='append', type=parse_owner_token_cache,
                        default=[], metavar='ACCOUNT=DIRECTORY',
                        help='Use a cached OAuth login for this uploader in favorites mode. May be repeated.')
    parser.add_argument('--config', help=f"Path to the Flickr configuration file. Defaults to {DEFAULT_CONFIG_PATH}.")
    parser.add_argument('--web-session', help='Path to a session file created by --obtain-web-session to enable authenticated downloads')
    parser.add_argument('--single-threaded', action='store_false', dest='threaded', help='Run in single-threaded mode (for debugging purposes)')
    parser.add_argument('--browser', choices=['chrome', 'firefox'], default='chrome', help='Browser to use for web session capture (default: chrome)')
    
    parser.add_argument('destination', nargs='?', help='Destination directory (not required for --obtain-web-session)')

    arguments = parser.parse_args()

    if arguments.owner_token_cache and (
            not arguments.favorites or arguments.find_missing or arguments.obtain_web_session):
        parser.error("--owner-token-cache requires --favorites in backup or download mode")
    if arguments.username is not None:
        arguments.username = arguments.username.strip()
        if not arguments.username:
            parser.error("--username cannot be empty")
        if arguments.find_missing or arguments.obtain_web_session:
            parser.error("--username is only used in backup or download mode")

    # Validate that destination is provided for operations that need it
    if not arguments.obtain_web_session and not arguments.destination:
        parser.error("destination is required except when using --obtain-web-session")

    destination = arguments.destination or ""
    
    # Setup logging
    log_level = logging.DEBUG if arguments.verbose else logging.INFO
    logger.setLevel(log_level)

    # Configure handlers
    handlers = []
    
    # Console handler
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter('%(message)s'))
    handlers.append(console_handler)
    
    # File handler if requested
    if arguments.log_file:
        file_handler = logging.FileHandler(arguments.log_file)
        file_handler.setFormatter(
            logging.Formatter('%(asctime)s %(levelname)s %(message)s', "%Y-%m-%d %H:%M:%S")
        )
        handlers.append(file_handler)
    
    # Clear any existing handlers and add new ones
    logger.handlers.clear()
    for handler in handlers:
        logger.addHandler(handler)

    # Run
    if arguments.obtain_web_session:
        logger.info("Launching browser to obtain Flickr session data...")
        success = obtain_web_session(arguments.obtain_web_session, arguments.browser, arguments.verbose)

    elif arguments.find_missing:
        logger.info("Searching for missing media files...")
        success = find_missing_files(destination, arguments.find_missing, arguments.verbose)
    
    else:
        if arguments.download:
            if not os.path.exists(arguments.download):
                logger.error("Download file %s does not exist.", arguments.download)
                sys.exit(1)
            logger.info("Running backup of images found in %s", arguments.download)
            with open(arguments.download, 'r') as f:
                ids = [id.strip() for id in f if id.strip() and not id.strip().startswith('#')]
        else:
            stamp_path = Path(destination) / STAMP_FILENAME
            from_date = arguments.from_date
            if not from_date and stamp_path.exists():
                from_date = stamp_path.read_text().strip()
            if not from_date:
                parser.error("--from is required when no previous backup timestamp is found")

        try:
            backup = configure_backup(arguments, destination)
        except (ValueError, flickrapi.exceptions.FlickrError, OSError) as e:
            logger.error("Could not configure Flickr backup: %s", e)
            sys.exit(1)

        if arguments.download:
            success = backup.download(ids, arguments.error_file)
        else:
            if arguments.favorites:
                logger.info(f"Running backup of favorites added since {from_date}")
            else:
                logger.info(f"Running backup of images updated since {from_date}")

            today = datetime.date.today().isoformat()
            success = backup.run(from_date, arguments.error_file)
            if success or not arguments.favorites:
                stamp_path.write_text(today)

    if not success:
        logger.info("Done, with errors.")
        sys.exit(2)

    logger.info("Done")

if __name__ == '__main__':
    main()