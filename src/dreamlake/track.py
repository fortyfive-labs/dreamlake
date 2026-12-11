"""
Track API - Time-series data tracking for ML experiments.

Tracks are used for storing continuous data series like training metrics,
validation losses, system measurements, etc.
"""

from typing import Dict, Any, List, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from .episode import Episode


class TrackBuilder:
    """
    Builder for track operations.

    Provides fluent API for appending, reading, and querying track data.

    .. code-block:: python

        # Append single data point
        episode.track("train_loss").append(value=0.5, step=100)

        # Append batch
        episode.track("train_loss").append_batch([
            {"value": 0.5, "step": 100},
            {"value": 0.45, "step": 101}
        ])

        # Read data
        data = episode.track("train_loss").read(start_index=0, limit=100)

        # Get statistics
        stats = episode.track("train_loss").stats()
    """

    def __init__(self, episode: 'Episode', name: str, description: Optional[str] = None,
                 tags: Optional[List[str]] = None, metadata: Optional[Dict[str, Any]] = None):
        """
        Initialize TrackBuilder.

        Args:
            episode: Parent Episode instance
            name: Track name (unique within episode)
            description: Optional track description
            tags: Optional tags for categorization
            metadata: Optional structured metadata (units, type, etc.)
        """
        self._episode = episode
        self._name = name
        self._description = description
        self._tags = tags
        self._metadata = metadata

    def append(self, _ts: Optional[float] = None, **kwargs) -> 'TrackBuilder':
        """
        Append a single data point to the track (buffered, call flush() to persist).

        The data point can have any structure. The _ts field is used for timestamp-based merging.

        Timestamp handling:
        - _ts=<number>: Use that timestamp (seconds since epoch)
        - _ts=-1: Inherit timestamp from previous append (across ALL tracks in episode)
        - _ts not provided: Auto-generate using time.time()

        Args:
            _ts: Timestamp in seconds since epoch (optional, auto-generated if not provided)
            **kwargs: Data point fields (flexible schema)

        Returns:
            self for method chaining

        .. code-block:: python

            # Auto-generated timestamp
            episode.track("loss").append(value=0.5, epoch=1)

            # Explicit timestamp
            episode.track("robot/position").append(q=[0.1, 0.2], _ts=1.234)

            # Inherit timestamp within same track (merge fields)
            episode.track("robot/state").append(q=[0.1, 0.2], _ts=1.0)
            episode.track("robot/state").append(v=[0.01, 0.02], _ts=-1)  # Uses _ts=1.0
            # After flush: {_ts: 1.0, q: [0.1, 0.2], v: [0.01, 0.02]}

            # Inherit timestamp across different tracks (sync pose + image)
            episode.track("robot/pose").append(position=[1.0, 2.0])  # _ts auto-generated
            episode.track("camera/left/image").append(image=img_data, _ts=-1)  # Same _ts!
        """
        # Prepare data dict
        data = kwargs.copy()
        if _ts is not None:
            data['_ts'] = _ts

        # Append to buffer (returns TrackBuilder)
        self._episode._append_to_track(
            name=self._name,
            data=data,
            description=self._description,
            tags=self._tags,
            metadata=self._metadata
        )
        return self

    def log(self, **kwargs) -> 'TrackBuilder':
        """
        Log a data point (ML-Dash compatible alias for append).

        This is an alias for append() with auto-generated timestamps.
        Use this method for ML-Dash style metrics logging.

        Args:
            **kwargs: Data point fields (flexible schema)

        Returns:
            self for method chaining

        .. code-block:: python

            # ML-Dash style metrics
            episode.metrics("train/loss").log(value=0.5, epoch=1)
            episode.metrics("train/accuracy").log(value=0.85, epoch=1)
        """
        return self.append(**kwargs)

    def append_batch(self, data_points: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        Append multiple data points in batch (more efficient than multiple append calls).

        Args:
            data_points: List of data point dicts

        Returns:
            Dict with trackId, startIndex, endIndex, count, bufferedDataPoints, chunkSize

        .. code-block:: python

            result = episode.track("metrics").append_batch([
                {"loss": 0.5, "acc": 0.8, "step": 1},
                {"loss": 0.4, "acc": 0.85, "step": 2},
                {"loss": 0.3, "acc": 0.9, "step": 3}
            ])
            print(f"Appended {result['count']} points")
        """
        if not data_points:
            raise ValueError("data_points cannot be empty")

        result = self._episode._append_batch_to_track(
            name=self._name,
            data_points=data_points,
            description=self._description,
            tags=self._tags,
            metadata=self._metadata
        )
        return result

    def flush(self) -> Optional[Dict[str, Any]]:
        """
        Flush buffered data for this track to storage/remote.

        This merges all buffered data points with the same _ts before writing.

        Returns:
            Result from backend (trackId, startIndex, endIndex, count, ...) or None if no data

        .. code-block:: python

            # Append and flush
            episode.track("robot/state").append(q=[0.1, 0.2], _ts=1.0)
            episode.track("robot/state").append(v=[0.01, 0.02], _ts=1.0)
            result = episode.track("robot/state").flush()
            # Writes merged: {_ts: 1.0, q: [0.1, 0.2], v: [0.01, 0.02]}

            # Can also chain
            episode.track("loss").append(value=0.5, epoch=1).flush()
        """
        return self._episode._flush_track(
            name=self._name,
            description=self._description,
            tags=self._tags,
            metadata=self._metadata
        )

    def read(self, start_index: int = 0, limit: int = 1000) -> Dict[str, Any]:
        """
        Read data points from the track by index range.

        Automatically flushes buffered data before reading.

        Args:
            start_index: Starting index (inclusive, default 0)
            limit: Maximum number of points to read (default 1000, max 10000)

        Returns:
            Dict with keys:
            - data: List of {index: str, data: dict, createdAt: str}
            - startIndex: Starting index
            - endIndex: Ending index
            - total: Number of points returned
            - hasMore: Whether more data exists beyond this range

        .. code-block:: python

            result = episode.track("train_loss").read(start_index=0, limit=100)
            for point in result['data']:
                print(f"Index {point['index']}: {point['data']}")
        """
        # Auto-flush before reading
        self.flush()

        return self._episode._read_track_data(
            name=self._name,
            start_index=start_index,
            limit=limit
        )

    def read_by_time(
        self,
        start_time: Optional[float] = None,
        end_time: Optional[float] = None,
        limit: int = 1000,
        reverse: bool = False
    ) -> Dict[str, Any]:
        """
        Read data points from the track by time range (MCAP-like API).

        Automatically flushes buffered data before reading.

        Args:
            start_time: Starting timestamp (seconds since epoch, inclusive). None = from beginning
            end_time: Ending timestamp (seconds since epoch, exclusive). None = to end
            limit: Maximum number of points to read (default 1000, max 10000)
            reverse: If True, return newest points first (default False)

        Returns:
            Dict with keys:
            - data: List of {index: str, data: dict, createdAt: str}
            - startTime: Starting timestamp (if provided)
            - endTime: Ending timestamp (if provided)
            - total: Number of points returned
            - hasMore: Whether more data exists beyond this range

        .. code-block:: python

            # Query last 10 seconds
            t_now = time.time()
            result = episode.track("robot/pose").read_by_time(
                start_time=t_now - 10.0,
                end_time=t_now,
                limit=1000
            )

            # Query all data in reverse (newest first)
            result = episode.track("robot/pose").read_by_time(reverse=True, limit=100)

            # Query from specific time to end
            result = episode.track("robot/pose").read_by_time(start_time=1234567890.0)
        """
        # Auto-flush before reading
        self.flush()

        return self._episode._read_track_data_by_time(
            name=self._name,
            start_time=start_time,
            end_time=end_time,
            limit=limit,
            reverse=reverse
        )

    def stats(self) -> Dict[str, Any]:
        """
        Get track statistics and metadata.

        Automatically flushes buffered data before querying stats.

        Returns:
            Dict with track info:
            - trackId: Unique track ID
            - name: Track name
            - description: Track description (if set)
            - tags: Tags list
            - metadata: User metadata
            - totalDataPoints: Total points (buffered + chunked)
            - bufferedDataPoints: Points in MongoDB (hot storage)
            - chunkedDataPoints: Points in S3 (cold storage)
            - totalChunks: Number of chunks in S3
            - chunkSize: Chunking threshold
            - firstDataAt: Timestamp of first point (if data has timestamp)
            - lastDataAt: Timestamp of last point (if data has timestamp)
            - createdAt: Track creation time
            - updatedAt: Last update time

        .. code-block:: python

            stats = episode.track("train_loss").stats()
            print(f"Total points: {stats['totalDataPoints']}")
            print(f"Buffered: {stats['bufferedDataPoints']}, Chunked: {stats['chunkedDataPoints']}")
        """
        # Auto-flush before getting stats
        self.flush()

        return self._episode._get_track_stats(name=self._name)

    def list_all(self) -> List[Dict[str, Any]]:
        """
        List all tracks in the episode.

        Automatically flushes all buffered tracks before listing.

        Returns:
            List of track summaries with keys:
            - trackId: Unique track ID
            - name: Track name
            - description: Track description
            - tags: Tags list
            - totalDataPoints: Total data points
            - createdAt: Creation timestamp

        .. code-block:: python

            tracks = episode.tracks.list()
            for track in tracks:
                print(f"{track['name']}: {track['totalDataPoints']} points")
        """
        # Auto-flush all tracks before listing
        self._episode._flush_all_tracks()

        return self._episode._list_tracks()
