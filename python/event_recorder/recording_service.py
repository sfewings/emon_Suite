"""
Recording service (TR-10): the one place a recording is started, stopped,
processed, published and deleted.

The GPS triggers in main.py and the routes in web_interface.py both call this,
so the two cannot drift apart. They had: auto-process was written twice, the
publish logic lived in a route, and a recording started from the web UI never
reached the service's own bookkeeping, so the clock-step repair skipped it and
shutdown did not end it.

Routes keep only the request and the response. Refusals come back as
RecordingError carrying the HTTP status that fits them.
"""

import json
import logging
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Dict, List, Optional

from . import photos, post_renderer, post_suggestions
from .live_summary import LiveSummaries
from .models import Artefacts, Database, ImageType, PostState, RecordingStatus

logger = logging.getLogger(__name__)


class RecordingError(Exception):
    """A request the service refuses, with the HTTP status a route should give it."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class RecordingService:
    """Owns the life of a recording, whoever asks for the change."""

    def __init__(self, database: Database, data_recorder=None,
                 plots_dir: str = "/data/plots",
                 uploads_dir: str = "/data/uploads",
                 charts_config: Optional[Dict] = None,
                 plot_defaults: Optional[Dict] = None,
                 raw_log_dir: Optional[str] = None,
                 wordpress_publisher=None,
                 wordpress_config: Optional[Callable[[], Dict]] = None,
                 event_configs: Optional[Callable[[], Dict]] = None,
                 post_config: Optional[Callable[[], Dict]] = None):
        """
        Args:
            database: Database instance
            data_recorder: DataRecorder, or None where nothing is recorded
                (tests, and a web interface run on its own)
            plots_dir: Generated plots and exports, one directory per recording
            uploads_dir: The crew's photos, one directory per recording
            charts_config: The `charts` service config section
            plot_defaults: The `plots` service config section
            raw_log_dir: Where emon_log writes the boat's daily .TXT logs
            wordpress_publisher: WordPressPublisher, or None when not configured
            wordpress_config: Returns the current `wordpress.default_site`
                section. A callable rather than a dict, because the config
                reloads while the service runs.
        """
        self.database = database
        self.data_recorder = data_recorder
        self.plots_dir = Path(plots_dir)
        self.uploads_dir = Path(uploads_dir)
        self.charts_config = charts_config
        self.plot_defaults = plot_defaults
        self.raw_log_dir = raw_log_dir
        self.wordpress_publisher = wordpress_publisher
        self.wordpress_config = wordpress_config
        # Returns the enabled event configs, {key: config}. A callable, like
        # wordpress_config, because the config reloads while the service runs.
        self.event_configs = event_configs
        # Returns the service config's `post` section: the category rules
        # (FR-30). A callable, as the others, because the config reloads.
        self.post_config = post_config
        self._suggestion_cache = {}
        self._computed_cache = {}
        # (taken_at, names) for crew_suggestions: not per recording, so it
        # cannot use _cached
        self._crew_cache = None
        # Distance, top speed and the track so far, kept up to date cheaply
        # while a recording runs (FR-31)
        self.live = LiveSummaries(database)

        # Recordings started by this process. Only these can have been written
        # on a clock that has since been corrected (main._check_for_clock_step).
        self._started_this_run = set()
        # The latest publish job per recording (TR-11). In memory: a restart
        # mid-publish loses the job, not the post, which is found again by
        # its stored id on the next attempt.
        self._publish_jobs = {}
        # When each recording waiting to publish was last tried
        self._pending_tries = {}
        self._lock = threading.Lock()

    @property
    def recordings_this_run(self) -> set:
        with self._lock:
            return set(self._started_this_run)

    def active_recording_ids(self) -> List[int]:
        """Recordings this process is recording now, whatever started them."""
        if not self.data_recorder:
            return []
        return self.data_recorder.get_active_recordings()

    # === Start and stop ===

    def start(self, name: str, description: str = "", topics: List[str] = None,
              trigger_type: str = "manual", event_key: str = "manual") -> int:
        """Create a recording and start recording its topics."""
        recording_id = self.database.create_recording(name, description,
                                                      trigger_type=trigger_type,
                                                      event_key=event_key,
                                                      record_topics=topics or [])
        if self.data_recorder:
            self.data_recorder.start_recording(recording_id, topics or [])
        with self._lock:
            self._started_this_run.add(recording_id)
        logger.info(f"Started recording {recording_id}: {name}")
        return recording_id

    def stop(self, recording_id: int) -> bool:
        """
        Stop an active recording, and process it if auto-process is on.

        Returns:
            True when auto-processing was started
        """
        recording = self._get(recording_id)
        if recording['status'] != RecordingStatus.ACTIVE:
            raise RecordingError(
                f"Recording is not active (status: {recording['status']})", 400)

        self._end(recording_id)

        # Asked to publish when it stopped: the publish draws the charts itself,
        # so auto-processing is not started as well, to draw them twice at once
        mode = self.database.publish_on_stop(recording_id)
        if mode and self.wordpress_publisher:
            logger.info(f"Recording {recording_id} stopped: publishing as asked ({mode})")
            self._pending_tries[recording_id] = time.monotonic()
            try:
                self.start_publish(recording_id, **self._publish_options(mode))
            except RecordingError as e:
                # The stop has happened whatever publishing makes of it; the
                # request stays, for publish_pending to try again
                logger.warning(f"Recording {recording_id}: could not start publishing: {e}")
            return False

        if self.database.get_setting('auto_process_on_stop', 'false') == 'true':
            self.process_in_background(recording_id)
            return True
        return False

    def suspend_all(self):
        """
        On shutdown: save what is buffered and stop listening, but leave every
        recording in progress active, to be resumed when the service starts
        again (recovery_manager). A restart mid-sail, an edit on the jetty or
        a container update, used to end the sail's recording here, and the
        anchor trigger will not start another away from the mooring, so the
        rest of the sail went unrecorded.
        """
        for recording_id in self.active_recording_ids():
            logger.info(f"Leaving recording {recording_id} active, to resume on restart")
            try:
                if self.data_recorder:
                    self.data_recorder.stop_recording(recording_id)
            except Exception as e:
                logger.error(f"Could not flush recording {recording_id}: {e}")

    def resume(self, recording_id: int, topics: List[str]):
        """Record an active recording's topics again, after a restart."""
        if self.data_recorder:
            # Counted once, here, so the status can go on from the right number
            self.data_recorder.start_recording(
                recording_id, topics,
                initial_count=self.database.get_recording_data_count(recording_id))
        logger.info(f"Resumed recording {recording_id}")

    def stop_all(self):
        """End every recording this process is recording."""
        for recording_id in self.active_recording_ids():
            logger.info(f"Stopping active recording {recording_id}")
            try:
                self._end(recording_id)
            except Exception as e:
                logger.error(f"Could not stop recording {recording_id}: {e}")

    def _end(self, recording_id: int):
        if self.data_recorder:
            self.data_recorder.stop_recording(recording_id)
        self.database.update_recording(
            recording_id,
            status=RecordingStatus.STOPPED,
            end_time=datetime.utcnow()
        )
        # Processed while still recording: the plots stop short of the end
        if self.database.get_recording(recording_id)['artefacts'] == Artefacts.FRESH:
            self.database.update_recording(recording_id, artefacts=Artefacts.STALE)

    # === Processing ===

    def process(self, recording_id: int, plot_config: List[Dict] = None,
                export_config: Dict = None) -> Dict:
        """Generate plots, statistics and export files. Returns the processor's results."""
        # Imported here: data_processor pulls in matplotlib, which the web
        # interface and the tests should not pay for until something is drawn
        from .data_processor import DataProcessor
        recording = self.database.get_recording(recording_id)
        if recording and recording['artefacts'] == Artefacts.ARCHIVED:
            raise RecordingError('Its data was cleaned up when it grew old: nothing is left to draw', 409)
        processor = DataProcessor(self.database, str(self.plots_dir),
                                  self.charts_config, self.plot_defaults,
                                  raw_log_dir=self.raw_log_dir)
        # Falsy, not just None: the web interface passes data.get('plot_config', []),
        # so an ordinary "process this" request arrives with an empty list meaning
        # "nothing specified", not "draw no charts".
        if not plot_config:
            plot_config = self._event_plot_config(recording_id)
        return processor.process_recording(recording_id, plot_config, export_config,
                                           skip_feeds=self._event_skip_feeds(recording_id),
                                           race=self._is_race(recording_id))

    def _event_config_for(self, recording_id: int) -> Dict:
        """The event config a recording was made under, or {} if it cannot be found."""
        if not self.event_configs:
            return {}
        recording = self.database.get_recording(recording_id)
        if not recording:
            return {}
        return self.event_configs().get(recording.get('event_key')) or {}

    def _event_plot_config(self, recording_id: int) -> Optional[List[Dict]]:
        """The charts the event config declares, or None to auto-generate everything.

        The event files have carried a `plots:` block since they were written, and until
        now nothing read it: every caller passed no plot_config and the processor fell
        straight through to auto-generation. Reading it is what lets a chart be composed
        by hand — all the temperatures together, the pack's cells against its voltage —
        rather than only as the grouping rules happen to fall.
        """
        plots = self._event_config_for(recording_id).get('plots')
        return plots or None

    def _is_race(self, recording_id: int) -> bool:
        """A race recording: started by enchantee_racing's race events (FR-32)."""
        start = self._event_config_for(recording_id).get('start_condition') or {}
        return isinstance(start, dict) and start.get('type') == 'race_event'

    def _event_skip_feeds(self, recording_id: int) -> List[str]:
        """Feed-name patterns the event config asks not to be charted at all."""
        return self._event_config_for(recording_id).get('skip_feeds') or []

    def process_in_background(self, recording_id: int) -> threading.Thread:
        def run():
            try:
                logger.info(f"Auto-processing recording {recording_id}")
                self.process(recording_id)
                logger.info(f"Auto-processing complete for recording {recording_id}")
            except Exception as e:
                logger.error(f"Auto-processing failed for recording {recording_id}: {e}")

        thread = threading.Thread(target=run, daemon=True,
                                  name=f"AutoProcess-{recording_id}")
        thread.start()
        logger.info(f"Auto-processing started for recording {recording_id}")
        return thread

    # === Status changes and deletion ===

    def reset_to_processed(self, recording_id: int) -> str:
        """
        Clear a failed process or publish so it can be tried again. Returns
        the stage the recording was at.

        Before TR-12 this was also how a published recording was made
        publishable again. That is no longer needed: a publish updates the
        recording's own post (TR-11). So a published recording is refused
        here, as anything else that has not failed is.
        """
        recording = self._get(recording_id)
        stage = recording['stage']
        if recording['post_state'] == PostState.PUBLISH_FAILED:
            # Back to where the post was before the attempt: none, unless
            # an earlier publish put it out
            self.database.set_post_state(
                recording_id,
                PostState.PUBLISHED if recording.get('wp_post_id') else PostState.NONE)
        elif recording['artefacts'] == Artefacts.FAILED:
            self.database.update_recording(recording_id, artefacts=Artefacts.NONE,
                                           error_message=None)
        else:
            raise RecordingError(f"Nothing to reset: the recording is {stage}", 400)
        logger.info(f"Recording {recording_id} reset (was {stage})")
        return stage

    def delete(self, recording_id: int):
        """Delete a stopped recording: its rows (by cascade), plots, exports and photos."""
        recording = self._get(recording_id)
        if recording['status'] == RecordingStatus.ACTIVE:
            raise RecordingError('Cannot delete active recording', 400)

        # The crew's photos as well as the generated files: nothing else would
        # ever remove them
        for files_dir in (self.plots_dir / str(recording_id),
                          self.uploads_dir / str(recording_id)):
            if files_dir.exists():
                shutil.rmtree(files_dir)

        self.database.delete_recording(recording_id)
        self.live.forget(recording_id)

    # === Cleaning up old recordings (TR-15) ===

    # Rows deleted a transaction at a time, with a pause between, so the
    # recorder's writes never wait past SQLite's 5 s lock timeout
    ARCHIVE_BATCH_ROWS = 10000
    ARCHIVE_PAUSE_SECONDS = 0.2

    @staticmethod
    def _ended(recording: Dict) -> datetime:
        value = recording.get('end_time') or recording['start_time']
        return value if isinstance(value, datetime) else datetime.fromisoformat(str(value))

    def archive_due(self, days: int, now: Optional[datetime] = None) -> List[Dict]:
        """
        Stopped recordings that ended more than `days` ago and still hold data,
        oldest first. Published or not: a published one is on WordPress, and one
        nobody published within the month is not going to be. Includes any whose
        clean-up was interrupted, which are archived but not yet empty.
        """
        cutoff = (now or datetime.utcnow()) - timedelta(days=days)
        due = []
        for recording in self.database.get_recordings_by_status(RecordingStatus.STOPPED):
            if self._ended(recording) >= cutoff:
                continue
            if recording['artefacts'] == Artefacts.PROCESSING:
                continue
            if recording['post_state'] == PostState.PUBLISHING:
                continue
            if (recording['artefacts'] == Artefacts.ARCHIVED
                    and not self.database.has_recording_data(recording['id'])):
                continue
            due.append(recording)
        due.sort(key=self._ended)
        return due

    def archive(self, recording_id: int,
                should_continue: Callable[[], bool] = lambda: True) -> bool:
        """
        Clean up one old recording: its data, plots and exports, and its photos
        if it was published (they are on WordPress). Kept: the recording, its
        draft and its post link, and an unpublished one's photos. Returns False
        if `should_continue` stopped it part way; it is finished next time.
        """
        recording = self._get(recording_id)
        if recording['status'] == RecordingStatus.ACTIVE:
            raise RecordingError('Cannot clean up an active recording', 400)
        published = recording['post_state'] in PostState.OWNED_BY_WORDPRESS

        # Marked first: nothing processes or publishes it from here on, and an
        # interruption leaves it archived, to be emptied by the next run
        self.database.update_recording(recording_id, artefacts=Artefacts.ARCHIVED)
        self.live.forget(recording_id)

        plots = self.plots_dir / str(recording_id)
        if plots.exists():
            shutil.rmtree(plots)
        self.database.delete_plot_images(recording_id)
        # Only the records: a 'log' export is the boat's daily log, referenced
        # where it lies in the raw log directory, and is never touched
        self.database.delete_recording_exports(recording_id)
        if published:
            uploads = self.uploads_dir / str(recording_id)
            if uploads.exists():
                shutil.rmtree(uploads)
            self.database.delete_photo_records(recording_id)

        deleted = 0
        while should_continue():
            batch = self.database.delete_recording_data_batch(recording_id,
                                                               self.ARCHIVE_BATCH_ROWS)
            deleted += batch
            if batch < self.ARCHIVE_BATCH_ROWS:
                logger.info(f"Cleaned up recording {recording_id}: {deleted} rows"
                            f"{' and its photos' if published else ''}")
                return True
            time.sleep(self.ARCHIVE_PAUSE_SECONDS)
        logger.info(f"Clean-up of recording {recording_id} paused after {deleted} rows")
        return False

    def clean_up_old(self, days: int, now: Optional[datetime] = None,
                     should_continue: Callable[[], bool] = lambda: True) -> List[int]:
        """Archive every recording that is due. Returns the ids finished."""
        finished = []
        for recording in self.archive_due(days, now):
            if not should_continue():
                break
            if self.archive(recording['id'], should_continue):
                finished.append(recording['id'])
        return finished

    # === Publishing ===

    def start_publish(self, recording_id: int, **options) -> Dict:
        """
        Start publishing in the background (TR-11) and return the job.

        Only what can be answered at once is checked here. Everything that
        talks to WordPress happens in the job, because from a phone hotspot
        that is minutes, and a request held open that long is one a phone
        gives up on while the upload carries on unseen.
        """
        if not self.wordpress_publisher:
            raise RecordingError('WordPress publisher not configured', 400)
        self._get(recording_id)

        with self._lock:
            job = self._publish_jobs.get(recording_id)
            if job and job['state'] == 'running':
                raise RecordingError('Already publishing this recording', 409)
            job = {
                'recording_id': recording_id,
                'state': 'running',
                'step': 'Starting',
                'done': 0,
                'total': 0,
                'post': None,
                'error': None,
                'status': None,
                'started_at': datetime.utcnow().isoformat(),
                'finished_at': None,
            }
            self._publish_jobs[recording_id] = job

        def progress(step, done, total):
            with self._lock:
                job.update(step=step, done=done, total=total)

        def run():
            try:
                # One button on the event page: a recording not yet processed,
                # or processed before it changed, is drawn first
                if self.database.get_recording(recording_id)['artefacts'] != Artefacts.FRESH:
                    progress('Drawing the charts', 0, 0)
                    results = self.process(recording_id)
                    if results.get('status') != 'success':
                        raise RecordingError(
                            f"Could not draw the charts: {results.get('error', 'processing failed')}", 500)
                post = self.publish(recording_id, progress=progress, **options)
                outcome = {'state': 'done', 'step': 'Published', 'post': post}
            except RecordingError as e:
                outcome = {'state': 'failed', 'error': str(e), 'status': e.status}
            except Exception as e:
                logger.error(f"Publishing recording {recording_id} failed: {e}")
                outcome = {'state': 'failed', 'error': str(e), 'status': 500}
            # A request to publish when it stopped is settled by anything but
            # WordPress being out of reach, which is worth waiting out. Before
            # the job says it has finished, so nothing reading the two sees a
            # publish that is done but still asked for.
            if outcome.get('status') != 503 and self.database.publish_on_stop(recording_id):
                self.database.set_publish_on_stop(recording_id, None)
            with self._lock:
                job.update(outcome, finished_at=datetime.utcnow().isoformat())

        threading.Thread(target=run, daemon=True,
                         name=f"Publish-{recording_id}").start()
        return self.publish_job(recording_id)

    # === Publish when the recording stops ===

    PUBLISH_MODES = ('publish', 'draft')
    # How often to try again, once stopped, while WordPress cannot be reached
    PENDING_RETRY_SECONDS = 300

    def set_publish_on_stop(self, recording_id: int, mode: Optional[str]) -> Optional[str]:
        """
        Publish when the recording stops, as 'publish' or 'draft'; or None to
        stop asking. Held on the server, so it holds whichever device asked
        and whether or not a page is open when the recording stops. A
        recording already stopped is published there and then.
        """
        recording = self._get(recording_id)
        if mode is not None and mode not in self.PUBLISH_MODES:
            raise RecordingError(f"Not a way to publish: {mode}", 400)
        if mode is not None:
            if not self.wordpress_publisher:
                raise RecordingError('WordPress publisher not configured', 400)
            if recording['post_state'] in PostState.OWNED_BY_WORDPRESS:
                raise RecordingError('Recording is already published; change the post in WordPress', 409)
            if recording['status'] != RecordingStatus.ACTIVE:
                # Stopped in the meantime: no reason to wait
                self.start_publish(recording_id, **self._publish_options(mode))
                return None
        self.database.set_publish_on_stop(recording_id, mode)
        return mode

    @staticmethod
    def _publish_options(mode: str) -> Dict:
        return {'auto_publish': False} if mode == 'draft' else {}

    def publish_pending(self):
        """
        Try again for stopped recordings still waiting to be published as
        asked, which is a recording that stopped while WordPress could not be
        reached: out at the mooring, say. Called each minute from the main
        loop; tries a recording at most every PENDING_RETRY_SECONDS.
        """
        now = time.monotonic()
        for recording_id, mode in self.database.pending_publishes():
            job = self.publish_job(recording_id)
            if job and job['state'] == 'running':
                continue
            last = self._pending_tries.get(recording_id)
            if last is not None and now - last < self.PENDING_RETRY_SECONDS:
                continue
            self._pending_tries[recording_id] = now
            try:
                self.start_publish(recording_id, **self._publish_options(mode))
            except RecordingError as e:
                # Nothing that waiting will mend: say so, and stop asking
                logger.warning(f"Recording {recording_id}: not published when it stopped: {e}")
                self.database.set_publish_on_stop(recording_id, None)

    def publish_job(self, recording_id: int) -> Optional[Dict]:
        """The latest publish job for a recording, as a copy, or None."""
        with self._lock:
            job = self._publish_jobs.get(recording_id)
            return dict(job) if job else None

    def publish(self, recording_id: int, category: str = 'Track Logs',
                auto_publish: Optional[bool] = None,
                progress: Optional[Callable[[str, int, int], None]] = None) -> Dict:
        """
        Publish a recording to WordPress, there and then. start_publish() runs
        this in the background; this is the work itself.

        A recording is one post for its whole life: once published, a later
        publish updates that post rather than making another. It refuses if
        the post was changed in wp-admin since, because that work would be
        overwritten, and creates a new post only if the old one is gone.

        Returns:
            The post dict from the publisher, including `failed_uploads`
        """
        if not self.wordpress_publisher:
            raise RecordingError('WordPress publisher not configured', 400)

        recording = self._get(recording_id)

        def step(text):
            if progress:
                progress(text, 0, 0)

        # One request to see whether the site can be reached at all,
        # before sending it a few dozen files. Publishing from a phone
        # hotspot with a stale resolver spent seven minutes failing
        # every upload in turn, each with its own retries, and said
        # only that publishing had failed. The status is left alone
        # here: the boat being off the air is not a fault in the
        # recording, and it should publish on the next attempt without
        # having to be reset first.
        step('Connecting to WordPress')
        reachable, detail = self.wordpress_publisher.test_connection()
        if not reachable:
            logger.error(f"Not publishing recording {recording_id}: {detail}")
            raise RecordingError(f'Cannot reach WordPress: {detail}', 503)

        post_id = self._existing_post_id(recording_id)

        images = self.database.get_recording_images(recording_id)
        if not images:
            raise RecordingError('No images found for recording', 400)

        inputs = self._gather(recording_id)
        # The statistics table and the interactive map stand in for their
        # PNGs, so a recording with only those still has something to post
        if not (inputs['images'] or inputs['statistics'] or inputs['map_htmls']):
            raise RecordingError('No image files found', 400)

        # Default publish mode from the main config's publish_status:
        # "publish" puts the post live at once, "draft" saves it as a draft.
        # The caller can still override it with an explicit auto_publish.
        if auto_publish is None:
            auto_publish = False
            if self.wordpress_config:
                try:
                    wp_cfg = self.wordpress_config()
                    if wp_cfg:
                        auto_publish = wp_cfg.get('publish_status', 'draft') == 'publish'
                except Exception:
                    pass

        # The draft as the page would show it, stored or not, so a recording
        # nobody wrote up still goes out with its suggested categories (FR-30)
        draft = self.get_draft(recording_id)
        blocks = draft['blocks']

        # The post's state from here on, never the recording's (TR-12). Set
        # only now, after the refusals above, which leave the post as it was.
        logger.info(f"Publishing recording {recording_id} to WordPress")
        self.database.set_post_state(recording_id, PostState.PUBLISHING)
        try:
            post = self.wordpress_publisher.publish_recording(
                recording_data=self._as_written(recording),
                images=inputs['images'],
                exports=inputs['exports'],
                statistics=inputs['statistics'],
                map_htmls=inputs['map_htmls'],
                category=category,
                auto_publish=auto_publish,
                post_id=post_id,
                progress=progress,
                blocks=blocks,
                draft=draft
            )
        except Exception as e:
            self.database.set_post_state(recording_id, PostState.PUBLISH_FAILED,
                                         f"WordPress publishing failed: {e}")
            raise

        if not post:
            self.database.set_post_state(recording_id, PostState.PUBLISH_FAILED,
                                         "WordPress publishing failed")
            raise RecordingError('Failed to create WordPress post', 500)

        self.database.save_post_ref(recording_id, post['id'],
                                    post.get('modified_gmt'), post.get('status'))
        # A WordPress draft is still WordPress's to finish (Q5); 'future' is
        # a post that will go live by itself, so it counts as published
        self.database.set_post_state(
            recording_id,
            PostState.WP_DRAFT if post.get('status') in ('draft', 'pending')
            else PostState.PUBLISHED)
        self.database.update_recording(recording_id, wordpress_url=post['link'])
        logger.info(f"Recording published: {post['link']}")
        post.setdefault('failed_uploads', [])
        return post

    def _existing_post_id(self, recording_id: int) -> Optional[int]:
        """
        The post to update, or None to create one.

        Raises RecordingError (409) when the post was edited in WordPress
        since this recording last published it.
        """
        ref = self.database.get_post_draft(recording_id)
        if not ref or not ref.get('wp_post_id'):
            self._refuse_if_published_untracked(recording_id)
            return None
        post_id = ref['wp_post_id']

        try:
            current = self.wordpress_publisher.get_post(post_id)
        except Exception as e:
            # Not knowing is not the same as it being gone: answering this
            # with a new post is how a recording ends up published twice
            raise RecordingError(f'Could not check post {post_id} in WordPress: {e}', 503)

        if current is None:
            logger.warning(f"Post {post_id} for recording {recording_id} is gone "
                           f"from WordPress; publishing a new one")
            return None

        if current.get('modified_gmt') != ref.get('wp_modified'):
            raise RecordingError(
                f"Post {post_id} has been edited in WordPress since it was published "
                f"from here (last changed {current.get('modified_gmt')} UTC). "
                f"Publishing again would overwrite that, so it has not been done.",
                409)
        return post_id

    def _refuse_if_published_untracked(self, recording_id: int):
        """
        A recording published before TR-11 has a link but no post id, and no
        record of when WordPress last changed the post. Publishing it again
        would make a second post, and there is no way to tell whether the
        first was edited in wp-admin since, which the Track Logs on
        enchantee.org often are. So while that post exists, refuse; once it
        has been deleted there, publish afresh.
        """
        link = self._get(recording_id).get('wordpress_url')
        if not link:
            return
        try:
            post = self.wordpress_publisher.find_post_by_link(link)
        except Exception as e:
            raise RecordingError(f'Could not check {link} in WordPress: {e}', 503)
        if post:
            raise RecordingError(
                f"This recording was published as {link} before the recorder kept "
                f"track of its posts, so it cannot tell whether that post has been "
                f"edited in WordPress since. Change it there, or delete it there and "
                f"publish again.", 409)
        logger.info(f"{link} is gone from WordPress; publishing recording "
                    f"{recording_id} as a new post")

    def _gather(self, recording_id: int) -> Dict:
        """
        What a post is made from, as files on the Pi: images (plots and
        photos), the statistics, the folium maps and the exports. Shared by
        publish and preview, so the preview is drawn from what would go out.
        """
        images = []
        for img in self.database.get_recording_images(recording_id):
            img_path = Path(img['image_path'])
            if img_path.exists():
                images.append({
                    'path': str(img_path),
                    'caption': img.get('caption', ''),
                    'image_type': img.get('image_type', ImageType.PLOT),
                    # When a photo was taken, or uploaded, to show photos in
                    # the order they happened (FR-29)
                    'taken_at': img.get('taken_at') or img.get('created_at'),
                })
            else:
                logger.warning(f"Image file not found: {img_path}")

        recording_plots = self.plots_dir / str(recording_id)

        # Statistics JSON sidecar if present; the PNG is left out because the
        # post renders the numbers as an HTML table
        statistics = None
        stats_json_path = recording_plots / 'statistics_summary.json'
        if stats_json_path.exists():
            try:
                with open(stats_json_path) as f:
                    statistics = json.load(f)
                images = [img for img in images
                          if Path(img['path']).name != 'statistics_summary.png']
            except Exception as e:
                logger.warning(f"Could not load statistics JSON: {e}")

        # Folium HTML maps; the matching PNGs are left out so the interactive
        # map replaces the static screenshot in the post
        map_htmls = []
        for html_file in sorted(recording_plots.glob('*.html')):
            map_htmls.append(str(html_file))
            images = [img for img in images if Path(img['path']).stem != html_file.stem]

        exports = []
        for exp in self.database.get_recording_exports(recording_id):
            exp_path = Path(exp['file_path'])
            if exp_path.exists():
                exports.append({
                    'path': str(exp_path),
                    'label': exp.get('label', exp['export_type'].upper()),
                    'export_type': exp['export_type']
                })

        return {'images': images, 'statistics': statistics,
                'map_htmls': map_htmls, 'exports': exports}

    # === Which recording the event page opens (FR-28) ===

    # Recordings started this close together are one outing: the boat's two
    # triggers both fire for every sail, a few seconds apart
    SAME_OUTING = timedelta(hours=12)

    def editor_default_keys(self, flag: str = 'editor_default') -> set:
        """Event keys marked `editor_default: true` (or another flag) in the event config."""
        if not self.event_configs:
            return set()
        try:
            return {key for key, config in self.event_configs().items()
                    if config.get(flag)}
        except Exception as e:
            logger.warning(f"Could not read the event config for {flag}: {e}")
            return set()

    def editor_choice(self) -> Dict:
        """
        The recording the event page opens with no id, and the others it
        could have opened, for the switcher.

        1. An active recording of an editor_first_while_recording event: the race
           recording, so notes and photos taken during a race go to the race (FR-32)
        2. An active recording of an editor_default event
        3. Otherwise the most recent active recording
        4. Otherwise the newest unpublished recording, preferring an
           editor_default one from the same outing. Only the same outing: a
           week-old unpublished anchor recording is not what today's crew want.

        Returns:
            {'recording': dict or None, 'candidates': [dict, ...]}, the
            candidates being the active recordings, or the unpublished ones
            from the chosen recording's outing
        """
        defaults = self.editor_default_keys()
        first = set()
        recordings = self.database.get_all_recordings(limit=200)

        active = [r for r in recordings if r['status'] == RecordingStatus.ACTIVE]
        if active:
            first = self.editor_default_keys('editor_first_while_recording')
        if active:
            pool = active
        else:
            pool = [r for r in recordings
                    if r['status'] == RecordingStatus.STOPPED
                    and r['post_state'] not in PostState.OWNED_BY_WORDPRESS]
            if pool:
                newest = self._started(pool[0])
                pool = [r for r in pool if newest - self._started(r) <= self.SAME_OUTING]
        if not pool:
            return {'recording': None, 'candidates': []}

        # get_all_recordings is newest first, and sorted() keeps that order
        # among equals, so this is: default event first, then most recent
        pool = sorted(pool, key=lambda r: (r.get('event_key') not in first,
                                           r.get('event_key') not in defaults))
        return {'recording': pool[0], 'candidates': pool}

    @staticmethod
    def _started(recording: Dict) -> datetime:
        value = recording['start_time']
        if isinstance(value, datetime):
            return value
        return datetime.fromisoformat(str(value))

    # === Drafts (FR-24) ===

    def layout(self) -> str:
        """
        The layout a new draft starts from, and a recording with no draft
        publishes as: the ship's log (FR-25, approved 2026-10-09). The
        `post_layout` setting can put 'track_log' back.
        """
        name = self.database.get_setting('post_layout', post_renderer.DEFAULT_LAYOUT)
        return name if name in post_renderer.LAYOUTS else post_renderer.DEFAULT_LAYOUT

    def default_blocks(self) -> List[Dict]:
        return [dict(block) for block in post_renderer.LAYOUTS[self.layout()]]

    def get_draft(self, recording_id: int) -> Dict:
        """
        The recording's draft: the stored one, or what a new one would start
        as. `stored` says which. Nothing is written until the first edit.
        """
        recording = self._get(recording_id)
        draft = self.database.get_draft(recording_id)
        if draft:
            draft['stored'] = True
        else:
            draft = {
                'title': recording['name'],
                'excerpt': self.written_description(recording),
                'categories': self.suggested_categories(recording),
                'crew': [],
                'story': '',
                'wind': '',
                'time_line': '',
                'blocks': self.default_blocks(),
                'revision': 0,
                'stored': False,
            }
        # The title is the recording's name, and the short description its
        # description: one of each, shown and changed the same everywhere,
        # the dashboard and its lists included, not a copy in the draft that
        # drifts from them
        draft['title'] = recording['name']
        draft['excerpt'] = self.written_description(recording)
        # What the recording says, for any line the crew have not typed over
        # (FR-26). Not a draft field: never stored, worked out afresh.
        draft['computed'] = self.computed_lines(recording)
        return draft

    def _write_through(self, recording_id: int, changes: Dict):
        """
        A title or short description saved as part of the draft is the
        recording's name or description. An empty title leaves the name as
        it was: the page saves as it goes, including while a title is
        cleared to be retyped, and a recording needs a name.
        """
        fields = {}
        if 'title' in changes and (changes['title'] or '').strip():
            fields['name'] = changes['title'].strip()
        if 'excerpt' in changes:
            fields['description'] = (changes['excerpt'] or '').strip()
        if fields:
            self.database.update_recording(recording_id, **fields)

    # Worked out from the recording's data, and the page asks every 5 s
    COMPUTED_SECONDS = 60

    def computed_lines(self, recording: Dict) -> Dict:
        """
        The time and wind lines as the recording has them (FR-26): "5:30-8:20"
        and "NNE 12-14 kts". While recording, the time runs to now.
        """
        def work():
            timing = dict(recording)
            if recording['status'] == RecordingStatus.ACTIVE:
                timing['end_time'] = datetime.utcnow()
            return {'time_line': post_renderer.log_time_line(timing),
                    'wind': post_suggestions.wind_line(self.database, recording['id'])}
        return dict(self._cached(self._computed_cache, recording, self.COMPUTED_SECONDS, work))

    def _cached(self, cache: Dict, recording: Dict, seconds: float, work):
        """
        `work()`'s answer for a recording, from `cache` while it still holds.

        While recording, an answer holds for `seconds`: the data is still
        arriving. Once stopped, the data cannot change, so the answer holds for
        as long as the recording is the same, its status, start and end: it is
        worked out again if the recording is resumed, when it stops and its end
        moves, or if the clock-step repair moves its times. Before this a
        finished recording was worked out afresh every minute the page was open.
        """
        identity = (recording['status'], str(recording.get('start_time')),
                    str(recording.get('end_time')))
        now = time.monotonic()
        cached = cache.get(recording['id'])
        if cached and cached[1] == identity:
            if recording['status'] != RecordingStatus.ACTIVE or now - cached[0] < seconds:
                return cached[2]
        answer = work()
        cache[recording['id']] = (now, identity, answer)
        return answer

    def written_description(self, recording: Dict) -> str:
        """
        The recording's description if the crew wrote it, else ''.

        A triggered recording starts with its event's description from the
        config, "Record when vessel departs from home anchor and stop when it
        returns", which says what the trigger does, not what the sail was.
        As a post's excerpt or opening paragraph it is noise. The crew do
        write descriptions of their own (the 7-Oct-2026 Track Log's crew and
        story were typed there), so only text identical to the config's is
        set aside.
        """
        text = (recording.get('description') or '').strip()
        if not text or not self.event_configs:
            return text
        try:
            config = self.event_configs().get(recording.get('event_key')) or {}
        except Exception:
            return text
        return '' if text == (config.get('description') or '').strip() else text

    def _as_written(self, recording: Dict) -> Dict:
        """A copy of the recording whose description is only ever the crew's."""
        return dict(recording, description=self.written_description(recording))

    def save_draft(self, recording_id: int, changes: Dict, base_revision: int) -> Dict:
        """
        Apply changes to the draft, if it is still at `base_revision`.

        Refused (409) when another save has happened since, and when
        WordPress already has the post (Q5). Unknown fields are refused
        (400), so a typo is an error rather than a change that vanishes.
        """
        self._check_draft_changes(recording_id, changes)

        draft = self.get_draft(recording_id)
        draft.update(changes)
        revision = self.database.save_draft(recording_id, draft, base_revision)
        if revision is None:
            current = self.get_draft(recording_id)
            raise RecordingError(
                f"The draft was changed elsewhere (now revision {current['revision']}, "
                f"this edit was based on {base_revision})", 409)
        # Only once the save has been accepted
        self._write_through(recording_id, changes)
        return self.get_draft(recording_id)

    def save_draft_fields(self, recording_id: int, changes: Dict) -> Dict:
        """
        Save some fields from the event page (FR-27). Unlike save_draft there
        is no revision to match: each field keeps its own, so another
        device's edit of a different field is never undone, and the later of
        two edits of one field stands.
        """
        self._check_draft_changes(recording_id, changes)
        self._write_through(recording_id, changes)
        self.database.save_draft_fields(recording_id, self.get_draft(recording_id), changes)
        return self.get_draft(recording_id)

    def _check_draft_changes(self, recording_id: int, changes: Dict):
        recording = self._get(recording_id)
        if recording['post_state'] in PostState.OWNED_BY_WORDPRESS:
            raise RecordingError('Recording is already published; change the post in WordPress', 409)
        unknown = set(changes) - set(self.database.DRAFT_FIELDS)
        if unknown:
            raise RecordingError(f"Not draft fields: {', '.join(sorted(unknown))}", 400)
        for field in ('categories', 'crew', 'blocks'):
            if field in changes and not isinstance(changes[field], list):
                raise RecordingError(f"{field} must be a list", 400)
        for block in changes.get('blocks', []):
            if not isinstance(block, dict) or block.get('type') not in post_renderer.BLOCK_TYPES:
                raise RecordingError(f"Not a block: {block}", 400)

    # === Photos (FR-29) ===

    PHOTO_TYPES = {'jpg', 'jpeg', 'png', 'gif', 'heic', 'heif'}

    def _refuse_if_owned(self, recording_id: int) -> Dict:
        recording = self._get(recording_id)
        if recording['post_state'] in PostState.OWNED_BY_WORDPRESS:
            raise RecordingError('Recording is already published; change the post in WordPress', 409)
        return recording

    def add_photo(self, recording_id: int, upload, caption: str = '') -> int:
        """
        Keep a photo from the event page: the original, a web copy and a
        thumbnail (photos.prepare), placed in time by when it was taken, or
        by when it arrived if the photo does not say.

        Args:
            upload: A werkzeug FileStorage
        """
        from werkzeug.utils import secure_filename
        self._refuse_if_owned(recording_id)

        name = secure_filename(upload.filename or '') or 'photo.jpg'
        if name.rsplit('.', 1)[-1].lower() not in self.PHOTO_TYPES:
            raise RecordingError(f"Not a photo: {name}", 400)

        directory = self.uploads_dir / str(recording_id)
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.utcnow().strftime('%Y%m%d_%H%M%S_%f')
        original = directory / f"{stamp}_{name}"
        upload.save(str(original))

        prepared = photos.prepare(original)
        return self.database.add_image(
            recording_id, str(prepared['web']), ImageType.USER_UPLOAD, caption or '',
            taken_at=prepared['taken_at'] or datetime.utcnow())

    def _photo(self, image_id: int) -> Dict:
        image = self.database.get_image(image_id)
        if not image or image['image_type'] != ImageType.USER_UPLOAD:
            raise RecordingError('Photo not found', 404)
        self._refuse_if_owned(image['recording_id'])
        return image

    def caption_photo(self, image_id: int, caption: str):
        self._photo(image_id)
        self.database.update_image_caption(image_id, caption or '')

    def remove_photo(self, image_id: int):
        image = self._photo(image_id)
        photos.remove(Path(image['image_path']))
        self.database.delete_image(image_id)

    # enchantee.org's categories as surveyed on 2026-10-09, for the event page
    # until FR-30 fetches the live list; offered in this order
    KNOWN_CATEGORIES = ["Ship's Log", "Track Logs", "Twilight", "Club event", "Rottnest",
                        "Dolphins", "Whales", "Maintenance", "No Sail", "Arduino"]

    def categories_available(self) -> List[str]:
        cached = self.database.get_setting('wp_categories')
        if cached:
            try:
                return json.loads(cached)
            except ValueError:
                pass
        return list(self.KNOWN_CATEGORIES)

    def crew_suggestions(self) -> List[str]:
        """
        Names to offer, the most often sailed first (FR-26, FR-30): from the
        crew lines of past Ship's Log posts, cached from the site, and from
        earlier drafts here.
        """
        now = time.monotonic()
        if self._crew_cache and now - self._crew_cache[0] < self.SUGGESTION_SECONDS:
            return list(self._crew_cache[1])
        drafts = post_suggestions.count_names(self.database.get_draft_crews())
        site = post_suggestions.load_json_setting(self.database, 'wp_crew_counts', {})
        names = post_suggestions.merge_counts(site, drafts)
        self._crew_cache = (now, names)
        return list(names)

    # The rules read the recording's data, and the page asks every 5 s; a
    # minute is as fresh as a suggestion needs to be
    SUGGESTION_SECONDS = 60

    def suggested_categories(self, recording: Dict) -> List[str]:
        """The categories the config's rules tick for this recording (FR-30)."""
        # An event that names its categories gets exactly those: a race is a Club
        # event, not also a Track Log or a Twilight sail because of when it ran (FR-32)
        own = (self._event_config_for(recording['id']).get('wordpress') or {}).get('categories')
        if own:
            return list(own)
        rules =(self.post_config() or {}).get('categories') if self.post_config else None
        if not rules:
            return ['Track Logs']
        return list(self._cached(
            self._suggestion_cache, recording, self.SUGGESTION_SECONDS,
            lambda: post_suggestions.suggest_categories(rules, recording, self.database)))

    def refresh_from_site(self) -> bool:
        """
        Learn the site's categories and past crew while it can be reached
        (FR-30): at the dock, or on a hotspot. Kept in the service settings,
        so the page has them at sea. Returns whether the site was reached.
        """
        if not self.wordpress_publisher:
            return False
        try:
            reachable, detail = self.wordpress_publisher.test_connection()
            if not reachable:
                logger.debug(f"Site not reachable for refresh: {detail}")
                return False
            categories = self.wordpress_publisher.list_categories()
            if categories:
                self.database.set_setting('wp_categories', json.dumps(categories))
            contents = self.wordpress_publisher.post_contents("Ship's Log")
            lines = [post_suggestions.crew_line(c) for c in contents]
            counts = post_suggestions.count_names(line for line in lines if line)
            if counts:
                self.database.set_setting('wp_crew_counts', json.dumps(counts))
            logger.info(f"Learnt {len(categories)} categories and {len(counts)} crew names "
                        f"from the site")
            return True
        except Exception as e:
            logger.warning(f"Could not refresh from the site: {e}")
            return False

    def page_state(self, recording_id: Optional[int],
                   media_url: Callable[[str], str]) -> Dict:
        """
        Everything the event page shows, in one answer, so a poll is one
        request. With no id, FR-28 chooses the recording.
        """
        choice = self.editor_choice()
        if recording_id:
            recording = self._get(recording_id)
        else:
            recording = choice['recording']
        if recording is None:
            return {'recording': None, 'candidates': []}
        rid = recording['id']

        draft = self.get_draft(rid)
        active = recording['status'] == RecordingStatus.ACTIVE
        timing = dict(recording)
        if active:
            timing['end_time'] = datetime.utcnow()
        photo_list = []
        for img in self.database.get_recording_images(rid):
            if img.get('image_type') != ImageType.USER_UPLOAD:
                continue
            url = media_url(img['image_path'])
            thumb = photos.thumb_path(Path(img['image_path']))
            photo_list.append({
                'image_id': img['id'],
                'url': url,
                'thumb_url': (f"uploads/{rid}/thumbs/{thumb.name}" if thumb.exists() else url),
                'caption': img.get('caption') or '',
                'taken_at': str(img.get('taken_at') or img.get('created_at') or ''),
            })
        photo_list.sort(key=lambda p: p['taken_at'])

        candidates = self._pickable(recording, choice['candidates'])
        return {
            'recording': {key: recording.get(key) for key in (
                'id', 'name', 'status', 'stage', 'artefacts', 'post_state', 'post_error',
                'start_time', 'end_time', 'event_key', 'wordpress_url')},
            'elapsed_seconds': int((self._started_end(timing) - self._started(recording))
                                   .total_seconds()),
            # Distance, top speed and the track so far (FR-31)
            'live': self.live.summary(rid),
            'time_line': post_renderer.log_time_line(timing),
            'draft': draft,
            'photos': photo_list,
            'candidates': [{key: c.get(key) for key in ('id', 'name', 'status', 'start_time', 'event_key')}
                           for c in candidates],
            'categories_available': self.categories_available(),
            'crew_suggestions': self.crew_suggestions(),
            'publish_job': self.publish_job(rid),
            'publish_on_stop': self.database.publish_on_stop(rid),
            'publisher': bool(self.wordpress_publisher),
            'can_publish': (bool(self.wordpress_publisher) and not active
                            and recording['post_state'] not in PostState.OWNED_BY_WORDPRESS),
        }

    # How far back the page's recording picker offers unpublished recordings
    PICKER_DAYS = 14
    PICKER_MAX = 20

    def _pickable(self, current: Dict, chosen: List[Dict]) -> List[Dict]:
        """
        What the Title field's picker offers, by title: the recording open now,
        FR-28's candidates (the outing's recordings), then anything else still
        recording or unpublished from the last two weeks, newest first.
        """
        cutoff = datetime.utcnow() - timedelta(days=self.PICKER_DAYS)
        others = [r for r in self.database.get_all_recordings(limit=200)
                  if r['status'] == RecordingStatus.ACTIVE
                  or (r['status'] == RecordingStatus.STOPPED
                      and r['post_state'] not in PostState.OWNED_BY_WORDPRESS
                      and self._started(r) >= cutoff)]
        picked, seen = [], set()
        for r in [current] + list(chosen) + others:
            if r['id'] not in seen:
                seen.add(r['id'])
                picked.append(r)
        return picked[:self.PICKER_MAX]

    def _started_end(self, recording: Dict) -> datetime:
        end = recording.get('end_time')
        if not end:
            return self._started(recording)
        return end if isinstance(end, datetime) else datetime.fromisoformat(str(end))

    def preview(self, recording_id: int, media_url: Callable[[str], str],
                layout: Optional[str] = None) -> str:
        """
        The post as it would be published, drawn by the same renderer from
        the same inputs, with image and download URLs on the Pi.

        Args:
            media_url: Turns a file path into the URL the Pi serves it at
            layout: Draw this layout instead of the draft's blocks, to
                compare (FR-25)
        """
        recording = self._get(recording_id)
        inputs = self._gather(recording_id)
        if inputs['statistics'] is None:
            # Not processed yet, perhaps still recording: what the live
            # summary knows, so the preview has numbers (FR-31)
            inputs['statistics'] = self._live_statistics(recording)
        draft = self.get_draft(recording_id)
        if layout:
            if layout not in post_renderer.LAYOUTS:
                raise RecordingError(f"No layout '{layout}'", 400)
            blocks = post_renderer.LAYOUTS[layout]
        else:
            blocks = draft['blocks']

        media = [dict(img, url=media_url(img['path']), large_url=media_url(img['path']),
                      id=None) for img in inputs['images']]
        downloads = [{'url': media_url(exp['path']), 'label': exp['label'],
                      'export_type': exp['export_type']} for exp in inputs['exports']]
        ctx = post_renderer.PostContext(self._as_written(recording), media=media,
                                        statistics=inputs['statistics'],
                                        map_htmls=inputs['map_htmls'],
                                        downloads=downloads, draft=draft)
        return post_renderer.render(blocks, ctx)

    def _live_statistics(self, recording: Dict) -> Optional[Dict]:
        live = self.live.summary(recording['id'])
        if not live['track']:
            return None
        timing = dict(recording)
        if recording['status'] == RecordingStatus.ACTIVE:
            timing['end_time'] = datetime.utcnow()
        stats = {'duration': post_renderer.format_duration(timing.get('start_time'),
                                                           timing.get('end_time')),
                 # km, as the processed statistics have it; shown as nm
                 'distance_km': live['distance_nm'] * 1.852}
        if live['max_sog'] is not None:
            stats['max_speed'] = live['max_sog']
        return stats

    # === Helpers ===

    def _get(self, recording_id: int) -> Dict:
        recording = self.database.get_recording(recording_id)
        if not recording:
            raise RecordingError('Recording not found', 404)
        return recording
