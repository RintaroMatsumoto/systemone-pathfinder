"""Python 3.13 標準ライブラリ（505 ファイル）を対象とした 100 問ベンチマークデータセット。

構成:
- LEXICAL_CASES  (35 問): 技術用語・標準名を含む自然なクエリ
- SEMANTIC_CASES (35 問): 正解ファイル名・親ディレクトリ名を単語境界で一切含まない意図言い換えクエリ
- NEGATIVE_CASES (30 問): Python 標準ライブラリに存在しない外部領域クエリ
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import List, Set, Tuple

STDLIB_SKIP_DIRS: Set[str] = {
    "site-packages",
    "__pycache__",
    "test",
    "tests",
    "idlelib",
    "tkinter",
    "turtledemo",
    "ensurepip",
    "venv",
    "__phello__",
    "_pyrepl",
    "lib2to3",
}

LEXICAL_CASES: List[Tuple[str, str, str]] = [
    ("lex_01", "Asyncio TaskGroup, create_task, gather, and coroutine scheduling", "asyncio/tasks.py"),
    ("lex_02", "Asyncio StreamReader and StreamWriter TCP socket streams", "asyncio/streams.py"),
    ("lex_03", "Collections deque, Counter, OrderedDict, and defaultdict containers", "collections/__init__.py"),
    ("lex_04", "Concurrent futures ThreadPoolExecutor for threaded worker execution", "concurrent/futures/thread.py"),
    ("lex_05", "Concurrent futures ProcessPoolExecutor for multiprocessing worker pools", "concurrent/futures/process.py"),
    ("lex_06", "CSV DictReader and DictWriter tabular comma-separated parser", "csv.py"),
    ("lex_07", "Datetime timezone, timedelta, date, and ISO 8601 timestamp arithmetic", "datetime.py"),
    ("lex_08", "Email MIMEText class for plain text MIME message construction", "email/mime/text.py"),
    ("lex_09", "Email Parser and BytesParser for RFC 5322 headers and payloads", "email/parser.py"),
    ("lex_10", "Gzip file compression and decompression with GzipFile", "gzip.py"),
    ("lex_11", "Hashlib SHA-256, SHA-512, BLAKE2b, and MD5 cryptographic digests", "hashlib.py"),
    ("lex_12", "HTMLParser streaming event-driven HTML and XHTML markup parser", "html/parser.py"),
    ("lex_13", "HTTPConnection and HTTPSConnection low-level HTTP/1.1 client", "http/client.py"),
    ("lex_14", "HTTPServer and BaseHTTPRequestHandler built-in web server", "http/server.py"),
    ("lex_15", "SimpleCookie HTTP Set-Cookie header parsing and serialization", "http/cookies.py"),
    ("lex_16", "Importlib metadata distribution versions and entry_points lookup", "importlib/metadata/__init__.py"),
    ("lex_17", "JSONDecoder for parsing JSON strings into Python objects", "json/decoder.py"),
    ("lex_18", "JSONEncoder for serializing Python objects to JSON format", "json/encoder.py"),
    ("lex_19", "RotatingFileHandler, TimedRotatingFileHandler, and SMTPHandler for logging", "logging/handlers.py"),
    ("lex_20", "Multiprocessing Pool with map, starmap, and apply_async", "multiprocessing/pool.py"),
    ("lex_21", "Pathlib Path, PosixPath, and WindowsPath filesystem objects", "pathlib/_local.py"),
    ("lex_22", "Regular expression re.compile, match, search, and sub", "re/__init__.py"),
    ("lex_23", "SQLite3 DB-API 2.0 Connection, Cursor, and embedded SQL queries", "sqlite3/dbapi2.py"),
    ("lex_24", "Subprocess Popen and run for spawning child processes and pipes", "subprocess.py"),
    ("lex_25", "TarFile POSIX tar archive extraction and creation with gzip or bz2", "tarfile.py"),
    ("lex_26", "Unittest TestCase assertions like assertEqual and assertRaises", "unittest/case.py"),
    ("lex_27", "Urllib parse urlparse, urljoin, and urlencode query utilities", "urllib/parse.py"),
    ("lex_28", "Urllib request urlopen and Request for fetching HTTP resources", "urllib/request.py"),
    ("lex_29", "Argparse ArgumentParser for CLI flags, subcommands, and help text", "argparse.py"),
    ("lex_30", "Base64 b64encode, b64decode, and URL-safe Base32/Base16 codecs", "base64.py"),
    ("lex_31", "Bisect_left and insort_right binary search on sorted sequences", "bisect.py"),
    ("lex_32", "Difflib SequenceMatcher and unified_diff text comparison", "difflib.py"),
    ("lex_33", "Heapq heappush, heappop, and nsmallest priority queue heap", "heapq.py"),
    ("lex_34", "HMAC keyed-hashing message authentication and compare_digest", "hmac.py"),
    ("lex_35", "ZipFile ZIP archive reading, writing, and ZipInfo inspection", "zipfile/__init__.py"),
]

SEMANTIC_CASES: List[Tuple[str, str, str]] = [
    ("sem_01", "Parsing Python source code into abstract syntax trees and walking syntax nodes", "ast.py"),
    ("sem_02", "Calculating leap years, weekday names, and monthly date grids", "calendar.py"),
    ("sem_03", "Incremental character encoding registry and byte-to-string stream transcoding", "codecs.py"),
    ("sem_04", "Reading and writing INI-style section key-value configuration files", "configparser.py"),
    ("sem_05", "Utilities for building with-statement managers, ExitStack, and resource cleanup", "contextlib.py"),
    ("sem_06", "Shallow and deep recursive duplication of arbitrary in-memory objects", "copy.py"),
    ("sem_07", "Decorator that auto-generates __init__, __repr__, and equality methods on classes", "dataclasses.py"),
    ("sem_08", "Fixed-point and arbitrary-precision base-10 floating arithmetic for finance", "decimal.py"),
    ("sem_09", "Defining symbolic named constant sets and bitmask flag types", "enum.py"),
    ("sem_10", "Unix shell-style wildcard pattern matching against filenames with asterisks", "fnmatch.py"),
    ("sem_11", "Exact rational number arithmetic using numerator and denominator pairs", "fractions.py"),
    ("sem_12", "Higher-order function tools including LRU memoization, partial application, and wraps", "functools.py"),
    ("sem_13", "C-style short and long command-line flag parsing compatible with POSIX", "getopt.py"),
    ("sem_14", "Prompting for sensitive user credentials on a terminal without echoing characters", "getpass.py"),
    ("sem_15", "Expanding filesystem pathname wildcards recursively to list matching files", "glob.py"),
    ("sem_16", "Introspecting live callables, function signatures, source lines, and stack frames", "inspect.py"),
    ("sem_17", "Manipulating IPv4 and IPv6 network blocks, CIDR subnets, and host addresses", "ipaddress.py"),
    ("sem_18", "Computing arithmetic mean, median, variance, and standard deviation of numeric data", "statistics.py"),
    ("sem_19", "Mapping filename extensions to IANA media content types such as image/png", "mimetypes.py"),
    ("sem_20", "Interactive source-level breakpoint stepping and post-mortem stack inspection", "pdb.py"),
    ("sem_21", "Binary object graph serialization and deserialization protocol for Python values", "pickle.py"),
    ("sem_22", "Formatting nested dictionaries and lists with readable indentation and width wrapping", "pprint.py"),
    ("sem_23", "Thread-safe synchronized FIFO, LIFO, and priority producer-consumer buffers", "queue.py"),
    ("sem_24", "Mersenne Twister stochastic number generation, shuffling, and sampling", "random.py"),
    ("sem_25", "Generating cryptographically strong tokens, passwords, and URL-safe nonces", "secrets.py"),
    ("sem_26", "High-level file copying, directory tree removal, and disk usage queries", "shutil.py"),
    ("sem_27", "Registering asynchronous OS interrupt handlers for SIGINT and SIGTERM", "signal.py"),
    ("sem_28", "Framework for writing synchronous TCP and UDP network daemon listeners", "socketserver.py"),
    ("sem_29", "Creating secure auto-deleted scratch files and temporary directories", "tempfile.py"),
    ("sem_30", "Reflowing paragraphs to fixed column widths and stripping common leading indentation", "textwrap.py"),
    ("sem_31", "OS-level concurrent execution primitives including Lock, RLock, Semaphore, and Event", "threading.py"),
    ("sem_32", "Extracting, formatting, and printing exception stack traces to strings", "traceback.py"),
    ("sem_33", "Generating 128-bit universally unique identifiers according to RFC 4122", "uuid.py"),
    ("sem_34", "Tracking objects without preventing garbage collection via non-owning pointers", "weakref.py"),
    ("sem_35", "Lightweight hierarchical markup parsing, XPath lookup, and tag tree serialization", "xml/etree/ElementTree.py"),
]

NEGATIVE_CASES: List[Tuple[str, str]] = [
    ("neg_01", "CUDA GPU tensor kernel scheduler for distributed transformer matrix multiplication"),
    ("neg_02", "Kubernetes pod autoscaling controller communicating over gRPC"),
    ("neg_03", "React virtual DOM reconciliation and JSX fiber tree renderer"),
    ("neg_04", "PostgreSQL B-tree WAL replication and MVCC vacuum daemon"),
    ("neg_05", "WebGL shader compiler and 3D raymarching scene graph engine"),
    ("neg_06", "Bluetooth Low Energy GATT characteristic peripheral broadcaster"),
    ("neg_07", "Bitcoin secp256k1 elliptic curve mining and UTXO mempool validator"),
    ("neg_08", "Apache Kafka partition rebalancing and ZooKeeper consumer group coordinator"),
    ("neg_09", "TensorRT INT8 quantization calibration and ONNX graph fusion optimizer"),
    ("neg_10", "iOS SwiftUI Metal render pipeline and CoreML neural engine bridge"),
    ("neg_11", "Redis Cluster hash slot migration and Raft consensus log engine"),
    ("neg_12", "Terraform HCL state locking backend for AWS S3 and DynamoDB"),
    ("neg_13", "GraphQL schema stitching resolver and Apollo Federation gateway"),
    ("neg_14", "gRPC protobuf compiler plugin generating C++ stub services"),
    ("neg_15", "Apache Spark RDD DAG scheduler and ShuffleBlockFetcherIterator"),
    ("neg_16", "Prometheus PromQL time-series TSDB compaction and alertmanager"),
    ("neg_17", "Nginx reverse proxy upstream keepalive pool and Lua filter module"),
    ("neg_18", "Docker overlayfs container image layer union mount driver"),
    ("neg_19", "OAuth2 SAML 2.0 Identity Provider XML assertion signer"),
    ("neg_20", "Elasticsearch Lucene inverted index shard segment merger"),
    ("neg_21", "Unreal Engine HLSL compute shader and Nanite virtualized geometry"),
    ("neg_22", "ROS2 DDS middleware SLAM occupancy grid mapping node"),
    ("neg_23", "Stripe payment intent webhook HMAC verification and subscription billing"),
    ("neg_24", "FFmpeg H.265 HEVC hardware video transcoding pipeline"),
    ("neg_25", "OpenCV SIFT keypoint descriptor and RANSAC homography estimator"),
    ("neg_26", "PyTorch autograd reverse-mode tape and CUDA memory allocator"),
    ("neg_27", "Solidity EVM bytecode compiler and gas metering opcode interpreter"),
    ("neg_28", "Git LFS pointer batch API server and content-addressable blob store"),
    ("neg_29", "Memcached slab allocator LRU eviction and consistent hashing ring"),
    ("neg_30", "Envoy sidecar proxy xDS dynamic route configuration listener"),
]


def get_stdlib_root() -> Path:
    """現在実行中の Python の標準ライブラリ Lib パスを返す。"""
    return (Path(sys.executable).parent / "Lib").resolve()


def validate_dataset(stdlib_root: Path) -> None:
    """全 70 正解ファイルの実在と SEMANTIC_CASES の禁止語ゼロを検証する。"""
    assert len(LEXICAL_CASES) == 35, f"Expected 35 lexical cases, got {len(LEXICAL_CASES)}"
    assert len(SEMANTIC_CASES) == 35, f"Expected 35 semantic cases, got {len(SEMANTIC_CASES)}"
    assert len(NEGATIVE_CASES) == 30, f"Expected 30 negative cases, got {len(NEGATIVE_CASES)}"

    seen_ids: Set[str] = set()
    for qid, query, rel in LEXICAL_CASES + SEMANTIC_CASES:
        assert qid not in seen_ids, f"Duplicate query_id: {qid}"
        seen_ids.add(qid)
        assert query.strip(), f"Empty query for {qid}"
        target = stdlib_root / rel
        assert target.is_file(), f"Missing target file for {qid}: {target}"

    for qid, query in NEGATIVE_CASES:
        assert qid not in seen_ids, f"Duplicate query_id: {qid}"
        seen_ids.add(qid)
        assert query.strip(), f"Empty query for {qid}"

    for qid, query, rel in SEMANTIC_CASES:
        q_lower = query.lower()
        p = Path(rel)
        forbidden: List[str] = []
        if p.stem != "__init__":
            forbidden.append(p.stem.lower())
        for part in p.parent.parts:
            if len(part) >= 3:
                forbidden.append(part.lower())

        for word in forbidden:
            pattern = rf"\b{re.escape(word)}\b"
            assert not re.search(pattern, q_lower), (
                f"Forbidden word {word!r} appeared in semantic query {qid}: {query!r}"
            )


if __name__ == "__main__":
    root = get_stdlib_root()
    validate_dataset(root)
    print("OK: 35 lexical + 35 semantic + 30 negative = 100 queries validated")
