"""
Event Recorder & WordPress Publisher - Main Service

Main entry point that orchestrates all components:
- Configuration management
- GPS trigger monitoring
- MQTT data recording
- Power outage recovery
"""

import json
import logging
import os
import signal
import sys
import time
import argparse
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import paho.mqtt.client as mqtt

from .models import Database, RecordingStatus
from .config_manager import ConfigManager
from .data_recorder import DataRecorder
from .trigger_monitor import GPSTriggerMonitor
from . import chart_map, race_analysis
from .recording_service import RecordingError, RecordingService
from .recovery_manager import RecoveryManager
from .web_interface import WebInterface
from .wordpress_publisher import WordPressPublisher

logger = logging.getLogger(__name__)


class EventRecorderService:
    """
    Main service class that coordinates all components.

    Manages lifecycle of GPS monitoring, data recording, and recovery.
    """

    def __init__(self, config_path: str, events_dir: str = None, data_dir: str = None):
        """
        Initialize event recorder service.

        Args:
            config_path: Path to service config file
            events_dir: Directory containing event configs
            data_dir: Data directory (database, plots)
        """
        logger.info("="*60)
        logger.info("Event Recorder & WordPress Publisher")
        logger.info("="*60)

        # Load configuration
        logger.info(f"Loading configuration from {config_path}")
        self.config = ConfigManager(config_path, events_dir)

        # Validate configuration
        errors = self.config.validate_config()
        if errors:
            logger.error("Configuration validation failed:")
            for error in errors:
                logger.error(f"  - {error}")
            raise ValueError("Invalid configuration")

        # Setup data directory
        if data_dir:
            self.data_dir = Path(data_dir)
        else:
            self.data_dir = Path(self.config.get('service.data_dir', '/data'))

        self.data_dir.mkdir(parents=True, exist_ok=True)
        logger.info(f"Data directory: {self.data_dir}")

        # Initialize database
        db_path = self.config.get_database_path()
        if not Path(db_path).is_absolute():
            db_path = self.data_dir / db_path
        logger.info(f"Database: {db_path}")
        self.database = Database(str(db_path))

        # MQTT configuration
        mqtt_config = self.config.get_mqtt_config()
        self.mqtt_broker = mqtt_config['broker']
        self.mqtt_port = mqtt_config['port']

        # Initialize components
        recording_config = self.config.get_recording_config()
        flush_interval = recording_config.get('buffer_flush_interval', 5)
        max_buffer_size = recording_config.get('max_buffer_size', 1000)

        self.data_recorder = DataRecorder(
            self.database,
            self.mqtt_broker,
            self.mqtt_port,
            flush_interval,
            max_buffer_size
        )

        self.trigger_monitor = GPSTriggerMonitor(
            self.mqtt_broker,
            self.mqtt_port
        )
        # The race event that starts a race recording belongs in it, and names it (FR-32)
        self.trigger_monitor.on_trigger_message = self._on_trigger_message

        self.recovery_manager = RecoveryManager(self.database)

        # Initialize WordPress publisher (optional)
        # get_wordpress_config() returns the default_site dict directly
        wp_config = self.config.get_wordpress_config()
        if wp_config and wp_config.get('site_url'):
            self.wordpress_publisher = WordPressPublisher(
                site_url=wp_config.get('site_url'),
                username=wp_config.get('username'),
                app_password=wp_config.get('app_password'),
                max_upload_mb=wp_config.get('max_upload_mb', 25),
            )
        else:
            self.wordpress_publisher = None

        # Every start, stop, process and publish goes through this, from the
        # triggers below and from the web interface alike (TR-10)
        self.recordings = RecordingService(
            self.database,
            data_recorder=self.data_recorder,
            plots_dir=str(self.data_dir / "plots"),
            uploads_dir=str(self.data_dir / "uploads"),
            charts_config=self.config.get('charts', {}),
            plot_defaults=self.config.get_plot_config(),
            raw_log_dir=self._raw_log_dir(),
            wordpress_publisher=self.wordpress_publisher,
            wordpress_config=self.config.get_wordpress_config,
            event_configs=self.config.get_enabled_event_configs,
            post_config=lambda: self.config.get('post', {}),
        )

        # Initialize web interface
        self.web_interface = WebInterface(
            database=self.database,
            service_manager=None,  # Will be set after service is fully initialized
            wordpress_publisher=self.wordpress_publisher,
            plots_dir=str(self.data_dir / "plots"),
            uploads_dir=str(self.data_dir / "uploads"),
            port=5000,
            charts_config=self.config.get('charts', {}),
            plot_defaults=self.config.get_plot_config(),
            raw_log_dir=self._raw_log_dir(),
            recording_service=self.recordings
        )
        self.web_thread = None

        # Triggered recordings by monitor: {monitor_id: recording_id}. Only
        # the triggers need this, to know which recording a stop belongs to;
        # what is recording overall is the service's to say.
        self.active_recordings = {}

        # A pair of readings to measure the clock against. Only recordings
        # made since the service started can have been written on a wrong
        # clock, so only those (self.recordings.recordings_this_run) are ever
        # moved; everything already in the database was written on some other
        # run and is not ours to correct.
        self._clock_reference = (time.time(), time.monotonic())

        # Running flag
        self.running = False

        # MQTT status publisher (separate client so it never interferes with data recording)
        self._status_mqtt_client = None
        self._status_publisher_thread = None

        # Set service manager reference for web interface
        self.web_interface.service_manager = self

        logger.info("Service initialized successfully")

    def start(self):
        """Start the service."""
        logger.info("Starting event recorder service")
        self.running = True

        try:
            # Run recovery first
            self._run_recovery()

            # Connect to MQTT
            logger.info("Connecting to MQTT broker")
            self.data_recorder.connect()
            self.trigger_monitor.connect()

            # Wait for MQTT connections
            time.sleep(2)

            if not self.data_recorder.connected:
                raise ConnectionError("Failed to connect data recorder to MQTT")
            if not self.trigger_monitor.connected:
                raise ConnectionError("Failed to connect trigger monitor to MQTT")

            # Setup event monitors from configuration
            self._setup_event_monitors()

            # Recordings interrupted by the last shutdown or a power cut
            self._resume_recordings()

            # Start MQTT recording status publisher
            self._start_status_publisher()

            # Start web interface in separate thread
            logger.info("Starting web interface on port 5000")
            self.web_thread = threading.Thread(
                target=self.web_interface.run,
                daemon=True,
                name="WebInterface"
            )
            self.web_thread.start()
            logger.info("Web interface started")

            logger.info("="*60)
            logger.info("Service started successfully")
            logger.info("Monitoring for GPS triggers...")
            logger.info("Web UI: http://localhost:5000")
            logger.info("="*60)

            # Old recordings cleaned up (TR-15): a while after starting, so the
            # boot's own work is done first, then daily
            self._clean_up_due = time.monotonic() + self.CLEAN_UP_FIRST_SECONDS
            self._clean_up_thread = None

            # Main loop
            self._run_main_loop()

        except Exception as e:
            logger.error(f"Service failed to start: {e}")
            raise

    def _raw_log_dir(self) -> Optional[str]:
        """Where emon_log writes the boat's daily .TXT logs, or None if not mounted.

        `service.raw_log_dir` in the config, or RAW_LOG_DIR in the environment, which
        is how a deployment that keeps its logs somewhere else says so. A configured
        directory that is not there is treated as not configured: the recorder is
        deployed on machines with no emon_log beside it, and a missing mount should
        cost a line in the log rather than an export that fails every recording.
        """
        configured = os.environ.get(
            'RAW_LOG_DIR', self.config.get('service.raw_log_dir', '/share/Input'))
        if not configured:
            return None
        if not Path(configured).is_dir():
            logger.info(f"No raw log directory at {configured}; "
                        "the boat's daily logs will not be attached to posts")
            return None
        return configured

    def _run_recovery(self):
        """Run power outage recovery on startup."""
        logger.info("Running recovery check")

        def process_callback(recording_id):
            logger.info(f"Recovery: recording {recording_id} needs processing")
            # TODO: Trigger data processing (Phase 2)
            # For now, just mark as stopped
            self.database.update_recording(recording_id, status=RecordingStatus.STOPPED)

        summary = self.recovery_manager.auto_recover(on_process_callback=process_callback)
        # Resumed once MQTT and the triggers are up (_resume_recordings)
        self._to_resume = summary.get('resume_ids', [])
        logger.info(f"Recovery complete: {summary}")

    def _resume_recordings(self):
        """
        Carry on the recordings a restart or a power cut interrupted.

        Each records its own topics again. A triggered one is handed back to
        its trigger, so the trigger's stop condition ends it as it would have:
        the anchor recording when the boat is back on the mooring, which may
        be at once if it already is. One whose event is no longer in the
        config has nothing that would ever stop it, so it is ended where its
        data ends instead.
        """
        for recording_id in getattr(self, '_to_resume', []):
            recording = self.database.get_recording(recording_id)
            if not recording or recording['status'] != RecordingStatus.ACTIVE:
                continue
            key = recording.get('event_key')
            config = self.config.get_enabled_event_configs().get(key) if key else None

            topics = json.loads(recording['record_topics']) if recording.get('record_topics') else None
            if topics is None and config:
                topics = config.get('record_topics', [])

            triggered = key not in (None, 'manual')
            if topics is None or (triggered and config is None):
                logger.warning(f"Recording {recording_id}: cannot resume (event '{key}' not "
                               f"in the config); ending it at its last data")
                self.database.update_recording(
                    recording_id, status=RecordingStatus.STOPPED,
                    end_time=self.database.last_data_time(recording_id) or datetime.utcnow())
                continue

            if triggered:
                earlier = self.active_recordings.get(key)
                if earlier is not None:
                    # Two of one event cannot both be running; keep the later
                    logger.warning(f"Recording {earlier}: superseded by {recording_id} of the "
                                   f"same event; ending it")
                    self.recordings.stop(earlier)
                if not self.trigger_monitor.resume_monitor(key, recording_id):
                    # Its monitor failed to set up: nothing would ever stop it
                    logger.warning(f"Recording {recording_id}: no monitor '{key}' to resume "
                                   f"with; ending it at its last data")
                    self.database.update_recording(
                        recording_id, status=RecordingStatus.STOPPED,
                        end_time=self.database.last_data_time(recording_id) or datetime.utcnow())
                    continue
                self.active_recordings[key] = recording_id

            self.recordings.resume(recording_id, topics)

    def _setup_event_monitors(self):
        """Setup GPS trigger monitors from event configurations."""
        event_configs = self.config.get_enabled_event_configs()

        if not event_configs:
            logger.warning("No enabled event configurations found")
            return

        logger.info(f"Setting up {len(event_configs)} event monitors")

        for event_name, event_config in event_configs.items():
            try:
                logger.info(f"Adding monitor: {event_name}")

                # Create callbacks
                def on_start(monitor_id, config, event_name=event_name):
                    return self._on_trigger_start(monitor_id, config, event_name)

                def on_stop(monitor_id, recording_id):
                    return self._on_trigger_stop(monitor_id, recording_id)

                # Add monitor
                self.trigger_monitor.add_monitor(
                    event_name,
                    event_config,
                    on_start=on_start,
                    on_stop=on_stop
                )

                logger.info(f"  Monitor '{event_name}' added successfully")

            except Exception as e:
                logger.error(f"Failed to add monitor '{event_name}': {e}")

    def _on_trigger_start(self, monitor_id: str, config: dict, event_name: str) -> int:
        """
        Handle start trigger.

        Args:
            monitor_id: Monitor identifier
            config: Event configuration
            event_name: Event name

        Returns:
            int: Recording ID
        """
        logger.info(f"START TRIGGER: {event_name}")

        # Create recording
        # Local time, not UTC: this name is what the crew reads in the web UI
        # and what becomes the blog post's title. The timestamps stored against
        # the recording stay UTC.
        recording_name = f"{event_name} - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}"

        recording_id = self.recordings.start(
            recording_name,
            config.get('description', ''),
            topics=config.get('record_topics', []),
            trigger_type=config.get('start_condition', {}).get('type', 'unknown'),
            event_key=event_name
        )

        self.active_recordings[monitor_id] = recording_id
        return recording_id

    def _on_trigger_message(self, recording_id: int, topic: str, payload: str,
                            timestamp: datetime):
        """
        The message that started a recording: written into it, and for a race, used
        to name it (FR-32).

        The name is the race as the race app heads it, "Opening Day Regatta · Course 1 ·
        Westerly breeze", which is what the Log page lists and what the post is titled
        until the crew change it. If the course cannot be read the trigger's own name
        stands.
        """
        self.data_recorder.buffer.add_message(recording_id, topic, payload, timestamp)
        if not topic.startswith('race/'):
            return
        try:
            course = json.loads(payload).get('course')
            cache = chart_map.ChartCache.from_config(self.config.get('charts', {}),
                                                     Path(self.config.get_plots_dir()))
            identity = race_analysis.course_identity(course, cache.document('courses'))
        except Exception as e:
            logger.warning(f"Recording {recording_id}: could not name the race: {e}")
            return
        if identity:
            self.database.update_recording(recording_id, name=identity['title'])
            logger.info(f"Recording {recording_id}: named '{identity['title']}'")

    def _on_trigger_stop(self, monitor_id: str, recording_id: int):
        """
        Handle stop trigger.

        Args:
            monitor_id: Monitor identifier
            recording_id: Recording ID
        """
        logger.info(f"STOP TRIGGER: monitor={monitor_id}, recording={recording_id}")

        if monitor_id in self.active_recordings:
            del self.active_recordings[monitor_id]

        # The crew may have stopped it from the web UI already. The service
        # refuses a recording that is not active, and that is the right answer
        # here too: it is already stopped, with the time they stopped it.
        try:
            self.recordings.stop(recording_id)
        except RecordingError as e:
            logger.info(f"Recording {recording_id} not stopped by trigger: {e}")
            return

        message_count = self.database.get_recording_data_count(recording_id)
        topics = self.database.get_recording_topics(recording_id)

        logger.info(f"Recording {recording_id} completed:")
        logger.info(f"  Messages: {message_count}")
        logger.info(f"  Topics: {len(topics)}")

    def _start_status_publisher(self):
        """Connect a dedicated MQTT client and start the 1-second status publisher thread."""
        try:
            client = mqtt.Client()
            client.connect(self.mqtt_broker, self.mqtt_port, keepalive=60)
            client.loop_start()
            self._status_mqtt_client = client
            logger.info("Status publisher MQTT client connected")
        except Exception as e:
            logger.warning(f"Could not connect status publisher to MQTT broker: {e} — status publishing disabled")
            return

        self._status_publisher_thread = threading.Thread(
            target=self._status_publisher_loop,
            daemon=True,
            name="StatusPublisher"
        )
        self._status_publisher_thread.start()
        logger.info("Recording status publisher started (1 s interval, topic: event_recorder/recording/<id>/status)")

    def _status_publisher_loop(self):
        """Publish recording status every second for each active recording.

        Queries the database rather than relying on the in-memory
        active_recordings dict so that manually-started recordings (via the
        web interface) are also included.
        """
        while self.running:
            try:
                active = self.database.get_recordings_by_status(RecordingStatus.ACTIVE)
                for recording in active:
                    self._publish_recording_status(recording['id'])
            except Exception as e:
                logger.debug(f"Status publisher loop error: {e}")
            time.sleep(1)

    def _publish_recording_status(self, recording_id: int):
        """Gather stats and publish a status message for one active recording."""
        if not self._status_mqtt_client:
            return
        try:
            recording = self.database.get_recording(recording_id)
            if not recording:
                return

            # Calculate elapsed duration
            start_raw = recording.get('start_time')
            duration_seconds = 0
            if start_raw:
                from dateutil import parser as _du
                start_dt = _du.parse(str(start_raw))
                # Normalise timezone: compare in UTC
                if start_dt.tzinfo is None:
                    now = datetime.utcnow()
                else:
                    now = datetime.now(timezone.utc)
                duration_seconds = max(0, int((now - start_dt).total_seconds()))

            hours, remainder = divmod(duration_seconds, 3600)
            minutes, seconds = divmod(remainder, 60)
            duration_str = f"{hours:02d}:{minutes:02d}:{seconds:02d}"

            # From the recorder's own count, not COUNT(*) over the recording's
            # rows every second, which competed with the writer: "database is
            # locked", and a stop that took 23 s on the dev rig (FR-31)
            message_count = self.data_recorder.message_count(recording_id)
            photo_count = self.database.get_recording_photo_count(recording_id)
            live = self.recordings.live.summary(recording_id)

            payload = {
                'recording_id': recording_id,
                'name': recording.get('name', ''),
                'duration': duration_str,
                'duration_seconds': duration_seconds,
                'message_count': message_count,
                'photo_count': photo_count,
                'distance_nm': live['distance_nm'],
                'max_sog': live['max_sog'],
                'start_time': str(recording.get('start_time', '')),
                'status': 'active',
            }

            topic = f"event_recorder/recording/{recording_id}/status"
            self._status_mqtt_client.publish(topic, json.dumps(payload), qos=0, retain=False)
            logger.debug(
                f"Status [{recording_id}] {duration_str} | "
                f"{message_count} msgs | {photo_count} photos"
            )

        except Exception as e:
            logger.warning(f"Could not publish status for recording {recording_id}: {e}")

    # A correction worth repairing a recording for. Ordinary discipline moves
    # the clock by milliseconds; the step this exists for was 244 days.
    CLOCK_STEP_THRESHOLD_SECONDS = 60

    def _check_for_clock_step(self):
        """
        Notice the clock being corrected, and repair what was recorded before.

        The Pi has no reliable time of its own at sea: a flat RTC backup leaves
        it booting into the past, and the GPS this would otherwise be set from
        has an internal aerial that often sees nothing until well into a
        passage. So a recording can begin hours before the clock becomes
        truthful, and would otherwise be stored half in one year and half in
        another, with a start time that never happened.

        The step is measured against the monotonic clock, which a correction
        does not touch, so the difference between the two is the size of the
        correction and exactly what the earlier rows are wrong by.
        """
        was_wall, was_mono = self._clock_reference
        now_wall, now_mono = time.time(), time.monotonic()
        self._clock_reference = (now_wall, now_mono)

        step = (now_wall - was_wall) - (now_mono - was_mono)
        if abs(step) < self.CLOCK_STEP_THRESHOLD_SECONDS:
            return

        logger.warning(
            f"Clock stepped by {timedelta(seconds=round(step))} "
            f"(now {datetime.now():%Y-%m-%d %H:%M:%S}). "
            f"Recordings started before this were written on the old clock."
        )

        for recording_id in sorted(self.recordings.recordings_this_run):
            try:
                moved = self.database.shift_recording_times(recording_id, step)
                logger.warning(
                    f"Recording {recording_id}: moved its start, end and "
                    f"{moved} data rows onto the corrected clock"
                )
            except Exception as e:
                logger.error(f"Could not correct recording {recording_id}: {e}")

    SITE_REFRESH_SECONDS = 30 * 60

    def _refresh_from_site(self):
        """In a thread of its own: from a hotspot it can take a minute to fail,
        and the clock-step check in this loop is not to wait for it."""
        if self.wordpress_publisher is None:
            return
        threading.Thread(target=self.recordings.refresh_from_site, daemon=True,
                         name="SiteRefresh").start()

    CLEAN_UP_FIRST_SECONDS = 600
    CLEAN_UP_EVERY_SECONDS = 86400
    # Sooner, when a recording starting stopped the last run part way
    CLEAN_UP_RETRY_SECONDS = 3600

    def _maybe_clean_up(self):
        """Start the clean-up of old recordings when it is due and nothing is being
        recorded. `recording.retention_days` in the config; 0 or absent is never."""
        days = self.config.get('recording.retention_days', 0) or 0
        if days <= 0 or time.monotonic() < self._clean_up_due:
            return
        if self._clean_up_thread and self._clean_up_thread.is_alive():
            return
        if self.recordings.active_recording_ids():
            return
        self._clean_up_due = time.monotonic() + self.CLEAN_UP_EVERY_SECONDS
        self._clean_up_thread = threading.Thread(target=self._clean_up, args=(days,),
                                                 daemon=True, name="CleanUp")
        self._clean_up_thread.start()

    def _clean_up(self, days: int):
        def carry_on():
            return self.running and not self.recordings.active_recording_ids()
        try:
            finished = self.recordings.clean_up_old(days, should_continue=carry_on)
            if finished:
                logger.info(f"Cleaned up {len(finished)} recordings older than {days} days")
            if self.recordings.archive_due(days):
                self._clean_up_due = time.monotonic() + self.CLEAN_UP_RETRY_SECONDS
        except Exception as e:
            logger.error(f"Clean-up of old recordings failed: {e}")

    def _run_main_loop(self):
        """Main service loop."""
        check_interval = 60  # Check every 60 seconds
        last_site_refresh = None

        while self.running:
            try:
                # Learn the site's categories and crew whenever it can be
                # reached (FR-30): first thing, then every half hour
                if (last_site_refresh is None
                        or time.monotonic() - last_site_refresh > self.SITE_REFRESH_SECONDS):
                    last_site_refresh = time.monotonic()
                    self._refresh_from_site()

                time.sleep(check_interval)

                # Check whether the clock has been corrected under us
                self._check_for_clock_step()

                # Check for configuration changes
                self.config.check_and_reload()

                # Recordings that stopped while WordPress was out of reach,
                # waiting to publish as asked on the Log page
                self.recordings.publish_pending()

                # Recordings old enough to clean up (TR-15)
                self._maybe_clean_up()

                # Log status
                if self.active_recordings:
                    logger.info(f"Active recordings: {len(self.active_recordings)}")

                # Get buffer status
                buffer_status = self.data_recorder.get_buffer_status()
                if buffer_status['buffer_size'] > 0:
                    logger.debug(f"Buffer: {buffer_status['buffer_size']} messages")

            except KeyboardInterrupt:
                logger.info("Received interrupt signal")
                break
            except Exception as e:
                logger.error(f"Error in main loop: {e}")

    def stop(self):
        """Stop the service gracefully."""
        logger.info("Stopping event recorder service")
        self.running = False

        # Every recording in progress is left active, its buffer saved, to be
        # resumed when the service starts again. Ending them here lost the
        # rest of any sail the service was restarted during.
        self.recordings.suspend_all()
        self.active_recordings.clear()

        # Shutdown status publisher
        if self._status_mqtt_client:
            self._status_mqtt_client.loop_stop()
            self._status_mqtt_client.disconnect()
            self._status_mqtt_client = None

        # Shutdown components
        self.data_recorder.shutdown()
        self.trigger_monitor.shutdown()

        # Show final stats
        db_stats = self.database.get_database_stats()
        logger.info("Service Statistics:")
        logger.info(f"  Total recordings: {db_stats['recordings_count']}")
        logger.info(f"  Total messages: {db_stats['recording_data_count']}")
        logger.info(f"  Database size: {db_stats['database_size_mb']:.2f} MB")

        logger.info("Service stopped")


def main():
    """
    Main entry point.

    Usage:
        python -m event_recorder.main --config /config/event_recorder_config.yml
    """
    parser = argparse.ArgumentParser(
        description='Event Recorder & WordPress Publisher Service',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Run with default settings
  python -m event_recorder.main --config /config/event_recorder_config.yml

  # Specify events directory
  python -m event_recorder.main --config /config/event_recorder_config.yml \\
      --events-dir /config/events

  # Specify data directory
  python -m event_recorder.main --config /config/event_recorder_config.yml \\
      --data-dir /data
        """
    )

    parser.add_argument(
        '--config',
        required=True,
        help='Path to service configuration file (event_recorder_config.yml)'
    )

    parser.add_argument(
        '--events-dir',
        help='Path to events configuration directory (optional)'
    )

    parser.add_argument(
        '--data-dir',
        help='Path to data directory for database and plots (optional)'
    )

    parser.add_argument(
        '--log-level',
        default='INFO',
        choices=['DEBUG', 'INFO', 'WARNING', 'ERROR'],
        help='Logging level (default: INFO)'
    )

    parser.add_argument(
        '--debug',
        action='store_true',
        help='Enable remote debugging via debugpy on port 5678'
    )

    parser.add_argument(
        '--wait-for-debugger',
        action='store_true',
        help='Pause startup until VSCode debugger attaches (implies --debug)'
    )

    args = parser.parse_args()

    # --wait-for-debugger implies --debug
    if args.wait_for_debugger:
        args.debug = True

    # Determine initial log level: CLI arg overrides LOG_LEVEL env var
    _env_log_level = os.environ.get('LOG_LEVEL', '').upper()
    _valid_levels = {'DEBUG', 'INFO', 'WARNING', 'ERROR'}
    if args.log_level != 'INFO':
        # Explicit CLI override
        initial_log_level = args.log_level
    elif _env_log_level in _valid_levels:
        initial_log_level = _env_log_level
    else:
        initial_log_level = args.log_level  # default 'INFO'

    # Setup logging
    logging.basicConfig(
        level=getattr(logging, initial_log_level),
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    # Enable remote debugging if DEBUG env var or --debug flag is set
    if args.debug or os.environ.get('DEBUG', '0') == '1':
        try:
            import debugpy
            debugpy.listen(("0.0.0.0", 5678))
            logging.info("debugpy listening on port 5678 - waiting for VSCode to attach...")
            if args.wait_for_debugger or os.environ.get('WAIT_FOR_DEBUGGER', '0') == '1':
                debugpy.wait_for_client()
                logging.info("Debugger attached")
        except ImportError:
            logging.warning("debugpy not installed - remote debugging unavailable (pip install debugpy)")

    # Create service
    try:
        service = EventRecorderService(
            args.config,
            args.events_dir,
            args.data_dir
        )

        # Apply logging settings from YAML config (only when no CLI/env override was given)
        _cfg_level = (service.config.get('logging.level') or '').upper()
        _cfg_format = service.config.get('logging.format') or ''
        _yaml_overrides_level = _cfg_level in _valid_levels and args.log_level == 'INFO' and not _env_log_level
        if _yaml_overrides_level:
            logging.getLogger().setLevel(getattr(logging, _cfg_level))
        if _cfg_format:
            for handler in logging.getLogger().handlers:
                handler.setFormatter(logging.Formatter(
                    fmt=_cfg_format,
                    datefmt='%Y-%m-%d %H:%M:%S'
                ))

        # Setup signal handlers for graceful shutdown
        def signal_handler(sig, frame):
            logger.info(f"Received signal {sig}")
            service.stop()
            sys.exit(0)

        signal.signal(signal.SIGINT, signal_handler)
        signal.signal(signal.SIGTERM, signal_handler)

        # Start service
        service.start()

    except Exception as e:
        logger.error(f"Service failed: {e}", exc_info=True)
        sys.exit(1)


if __name__ == '__main__':
    main()
