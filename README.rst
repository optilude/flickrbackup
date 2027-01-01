Flickr Incremental Backup
=========================

A tool for incremental photo and video backups from `Flickr <https://www.flickr.com/>`_.

NOTE: Due to possible abuse, the default API key may not work. You are encouraged
to create your own private API key in Flickr settings and use it as described
below.

Installation
-------------

Requires Python 3 and ``pip``::

    $ pip install flickrbackup

To capture a browser session, also install Selenium::

    $ pip install selenium

Session capture requires Chrome/Chromium or Firefox and a compatible WebDriver.

Usage
-----

Flickr limits which originals are available through its API, depending on the
account type and download permissions. For a complete export of your own
originals, use `Request My Flickr Data <https://www.flickrhelp.com/hc/en-us/articles/4404079675156-Downloading-content-from-Flickr>`_.

The first time you run flickrbackup, you should specify a start date, using the
format ``YYYY-MM-DD``::

    $ flickrbackup.py -f 2012-02-28 photos

This will ask you to visit a URL to authorize flickrbackup with your
Flickr account, if you haven't already. You will then be given a short token
by Flickr, which you must type into the console. This token is saved for future
use so you shouldn't need any manual intervention again, unless you or Flickr
revoke the token.

Once authorised, flickrbackup will download available photos and videos for the
authorised account that have been created or updated on or after the start date
(February 28th, 2012 in this case) into the directory specified (``photos`` in
this case). Items are organised into subfolders by set and the year, month and
day they were taken. If an item appears in multiple sets, it will be copied into
both set directories. Metadata such as the title, description, tags and other
information will be placed in a file with a ``.txt`` extension next to the image
file. The image file name is based on the Flickr id of the image.

An incremental run writes a ``.stamp`` file containing the date it started.
An incomplete favorites run leaves the stamp unchanged; a regular account
backup that finishes with individual download failures still updates it.
Subsequent scheduled runs can pick up from that date without ``-f``::

    $ flickrbackup.py /path/to/photos

Here, we have also omitted the "-v" (verbose) flag, which means only errors and
important messages are output to the console, as well as a log of the ids of the
photos that have been processed (mostly as a progress indicator).

It may be useful to log important messages to a file. In this case, use the
``--log-file`` (``-l``) option (with or without the ``-v`` flag to control the
amount of information output)::

    $ flickrbackup.py -l /var/log/flickrbackup.log /path/to/photos

The log file includes a timestamp and level (for example, ``INFO`` or
``WARNING``).

Failed downloads are retried once by default. Use ``--retry N`` to change
the retry count or ``--retry 0`` to disable retries. Remaining failures are
logged.

We can store a list of the ids of the photos and videos that were not correctly
processed by using the ``--error-file`` (``-e``) flag::

    $ flickrbackup.py -e /path/to/photos/errors.txt /path/to/photos

Later, we can attempt to manually re-process just these photos using the
``--download`` (``-d``) option::

    $ flickrbackup.py --download /path/to/photos/errors.txt /path/to/photos

``--error-file`` appends to the file. When retrying, use a different output
file to keep only the IDs that still fail.

Backing up favorites
~~~~~~~~~~~~~~~~~~~~

``--favorites`` backs up the favorites of the primary account selected by
``--username`` or ``--token-cache``. Files are organised by date, not by album.
Flickr can restrict `original size lookups <https://www.flickr.com/services/api/flickr.photos.getSizes.html>`_
to the uploader. If you have permission and an OAuth login for the uploader,
add their cache to ``[token-caches]`` under `Configuring accounts`_.

In favorites mode, other configured caches are used only for media uploaded
by their respective accounts; they don't change whose favorites are listed.
Owner caches must already be authorized with the same API key as the primary
account. A missing, invalid, or mismatched owner login stops the run without
prompting. You can add or override an owner cache with the repeatable
``--owner-token-cache ACCOUNT=DIRECTORY`` option.

For a still photo without a matching owner cache, the script can use the
original URL Flickr supplies in the favorites list. If Flickr doesn't supply
an original URL, the script reports the failure rather than saving a smaller
copy.

An incomplete favorites run exits with status 2, appends failed IDs to
``--error-file`` if supplied, and leaves ``.stamp`` unchanged. Rerun with
``--keep-existing`` to avoid downloading successful files again, or pass the
failed IDs to ``--favorites --download FILE`` with the same token options.
When owner caches are supplied, retry by ID looks up the IDs in the primary
account's current favorites, including older favorites. IDs no longer listed
are reported as failures.

Web Session Authentication
~~~~~~~~~~~~~~~~~~~~~~~~~~

Some media downloads can fail even after the API returns a URL. A saved
browser session can help authenticate the download, but it does not change
API permissions. You can capture a session on a desktop and copy it to
the machine that runs the backup.

First, capture an authenticated session by launching a browser and logging in::

    $ flickrbackup.py --obtain-web-session session.json

This will open a browser window to Flickr's login page. Log in to your account,
then press Enter in the console. The session data (including cookies) will be
saved to ``session.json``.

**Note:** This will only work in a windowed environment e.g. MacOS, Windows or
a Linux desktop.

**Warning:** The session file contains credentials. Keep it out of version
control and restrict access to the account running the backup::

    $ chmod 600 session.json

Pass the file with ``--web-session`` or configure it under `Configuring accounts`_.
Capture a new session if it expires::

    $ flickrbackup.py --web-session session.json <other options as needed> /path/to/photos

By default, Chrome is used for session capture, but you can specify Firefox::

    $ flickrbackup.py --obtain-web-session session.json --browser firefox

Finding Missing Files
~~~~~~~~~~~~~~~~~~~~~

If you suspect some media files failed to download but have metadata files,
you can find them using::

    $ flickrbackup.py --find-missing missing.csv /path/to/photos

This will search for ``.txt`` metadata files that don't have corresponding
media files and output a CSV file with photo IDs, URLs, and directories.
You can then use this information to retry downloads or investigate issues.

If you want to specifically download these files, you can copy the first
column of the CSV file to a text file and use it with the
``--download`` option. To do this on the command line::

    $ tail -n +2 missing.csv | cut -d',' -f1 > redownload_missing.txt
    $ flickrbackup.py --download redownload_missing.txt --web-session session.json /path/to/photos

If you are using the ``--favorites`` mode and have failed downloads
(saved via ``--error-file``), you can retry them while preserving the favorites behavior
by combining ``--download`` and ``--favorites``::

    $ flickrbackup.py --download errors.txt --favorites /path/to/photos

This keeps the same date-only layout. Use the same account settings as the
original run.

Known limitations
-----------------

* Movie files will always get the extension ``.mov``, even if originally
  uploaded as e.g. ``.avi`` or ``.mpg``, because Flickr doesn't provide a
  means of discovering the original file extension.
* Photos that are deleted or moved between sets after being backed up will
  remain in the backup.

Logging out
-----------

OAuth tokens are stored in a database in `~/.flickr/oauth-tokens.sqlite`. If
you need to, you can delete this file to force re-authorization. You can also
use the ``--token-cache`` option to specify a different location for this database,
including an empty directory, which will again force re-authentication.

Using your own Flickr API key
-----------------------------

By default, flickrbackup uses a built-in Flickr API key. To use your own, either:

* create a config file at ``~/.flickr/flickrbackup.ini`` (or pass another path
  with ``--config``)::

    [flickr]
    api_key = your-api-key
    api_secret = your-api-secret

  and make it readable only by you (``chmod 600 ~/.flickr/flickrbackup.ini``), or

* set the ``FLICKR_API_KEY`` and ``FLICKR_API_SECRET`` environment variables.

Environment variables take precedence over the config file. The config file is
recommended for scheduled jobs (e.g. cron with ``su -c``), because cron runs
with a minimal environment and the secret stays out of the crontab and process
list. ``~`` is resolved against the home directory of the user running the script.

Note that OAuth tokens are tied to the API key, so after changing the key you may
need to re-authorize (see above).

Configuring accounts
--------------------

Add account paths to the same INI file (``~/.flickr/flickrbackup.ini`` by
default, or pass ``--config``)::

    [token-caches]
    user1 = /data/dot-flickr-user1
    user2 = /data/dot-flickr-user2

    [web-sessions]
    user1 = /data/web-session-user1.json
    user2 = /data/web-session-user2.json

Use Flickr usernames as keys (case-insensitive). Paths support ``~``;
relative paths are relative to the INI file. Use ``--username`` to choose
the primary account::

    $ flickrbackup.py --username user1 --favorites /path/to/faves

Use ``--from YYYY-MM-DD`` on the first incremental run. The selected account
needs a token cache; its web session is optional. Explicit ``--token-cache``
and ``--web-session`` override its configured paths. The OAuth login must match
``--username``. To create a web session, use ``--obtain-web-session FILE`` and
sign into the corresponding account in the browser.

In favorites mode, a matching uploader's web session takes precedence for
that uploader's downloads if their OAuth cache is configured and verified.
Otherwise, downloads use the primary web session if one is available.

Changelog
---------

Version 0.13, released 2027-01-01
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Select the primary account with ``--username`` and configure per-account
  OAuth cache and browser session paths in the INI file.
* Use the uploader's OAuth login for favorites backups and retries when a
  matching cache is configured. Use ``--owner-token-cache`` to add or override
  an uploader cache on the command line.
* Use original URLs from the favorites list when available for still photos
  without a matching cache. Report unavailable originals without stopping the
  batch or advancing ``.stamp`` on an incomplete run.
* Allow ``--find-missing`` without a backup date and correctly read metadata
  URLs containing percent escapes.
* Keep cached OAuth tokens when Flickr reports a temporary login error.

Version 0.12.7, released 2026-11-20
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Allow the Flickr API key and secret to be set via a config file
  (``~/.flickr/flickrbackup.ini`` or ``--config``) or the ``FLICKR_API_KEY`` /
  ``FLICKR_API_SECRET`` environment variables


Version 0.12.6, released 2025-07-23
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix an error with --keep mode

Version 0.12.5, released 2025-07-20
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix retry logic even when there is an early Flickr error.

Version 0.12.4, released 2025-07-20
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Added support for combining ``--favorites`` and ``--download`` options to ensure consistent
  behavior when retrying failed favorites downloads. When both flags are used together,
  the download mode will behave like favorites mode (no set directories, store-once behavior).

Version 0.12.3, released 2025-07-17
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Be more careful with error codes when failing due to invalid parameters

Version 0.12.2, released 2025-07-17
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix a bug where the start date was not being set correctly when running
  the script without a ``--from-date`` argument in favourites mode

Version 0.12.1, released 2025-07-17
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Avoid the need to specify the photos directory when using ``--obtain-web-session``

Version 0.12, released 2025-07-17
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Added web session support for authenticated downloads to help with photos/videos that require browser authentication
* Added ``--obtain-web-session`` option to capture authenticated browser session data
* Added ``--web-session`` option to use captured session data for downloads
* Added ``--find-missing`` option to identify missing media files (which may require)
  a web session to work
* Modernized HTTP operations by replacing ``urllib`` with ``requests`` library
* Enhanced cookie handling for better authentication support

Version 0.11.3, released 2025-07-15
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Write the download url to the metadata file, to make it easier to manually
  download files that flickrbackup could not download (e.g. due to a 404 error)
* Save metadata files even if the download fails with a 404 error. This, plus
  logging that indicates when this happens, should make it possible to manually
  download videos that Flickr refuses to let the script download.

Version 0.11.2, released 2025-07-14
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix a typo in an error message

Version 0.11.1, released 2025-07-14
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Return exit status 2 if the script completed but some items had errors
  (status 1 will still mean an unexpected error occurred)

Version 0.11, released 2025-07-13
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix video image download issue (see below)
* Improve logging of errors when Flickr flat out refuses to let you download a video

**NOTICE**: It is likely that previous versions of ``flickrbackup`` incorrectly
downloaded videos as images. That is, the ``.mov`` file might contain an image
(a thumbnail) rather than the video itself. This has now been fixed, but you
may need to re-download the affected videos. If you have a lot of files, this
could be tricky. The following Bash shell commands can help you identify which
images are suspicious:

.. code-block:: bash

  # Go to the root of the directory where flickrbackup will have downloaded its files
  $ cd /backups/directory

  # Run the following command from this directory, all in one go
  $ find . -type f -name "*.mov" | while read -r filepath; do
    mimetype=$(file --mime-type -b "$filepath")
    if [[ "$mimetype" != video/* ]]; then
      id=$(basename "$filepath" .mov)
      size=$(du -h "$filepath" | cut -f1)
      echo "$id,$filepath,$size"
    fi
  done | tee movie_files.csv

  # This will create a file named `movie_files.csv` in the current directory
  # that shows files, path, and sizes of videos with the wrong MIME type.
  
  # If you want to re-download all these files, do the following:
  $ cat movie_files.csv | cut -d',' -f1 > redownload_movies.txt
  $ flickrbackup.py --download redownload_movies.txt <other options> .

Please make sure the ``file`` utility is installed on your system.

Version 0.10.3, released 2025-07-11
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Make the downloader more resilient to missing files
* Add new `--single-threaded` option to disable threading for easier debugging
* Fix a defect whereby "download" mode would not correctly use the `--token-cache` option

Version 0.9.1, released 2019-08-15
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Make metadata files use UTF-8 by default

Version 0.9.0, released 2019-08-15
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Migrate to Python 3 and new `flickrapi` library
* Make use of new command line solution for getting the auth token, thereby
  making it easier to run on a remote server.

Version 0.8.4, released 2019-01-08
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix README to stop referring to a defunct website in the installation instructions

Version 0.8.3, released 2018-10-03
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fix encoding error with set names


Version 0.8.2, released 2013-07-29
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Attempt to fix missing README.rst issue in tarball

Version 0.8.1, released 2013-06-01
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Fixed potential issue with copying directories to sets they are already in

Version 0.7, released 2013-01-01
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Added ``--log-file`` option
* Added ``-download`` option
* Added ``--retry`` and ``--error-file`` options

Version 0.6, released 2012-12-31
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Exit with a nonzero return code on failure

Version 0.5, released 2012-12-31
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Allow set names with characters that are not valid directory names
* Print erroneous items at the end of the run

Version 0.4, released 2012-12-31
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* In non-verbose mode, print photo id instead of just "." for each completed
  download.

Version 0.3, released 2012-12-31
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

* Added ``--store-once`` and ``--keep-existing`` options
* Removed ``--username`` option - you must authenticate as the user to use
