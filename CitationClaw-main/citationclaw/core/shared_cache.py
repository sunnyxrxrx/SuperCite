"""Five logical cache levels, immutable blobs, SQLite leases and explicit outcomes."""
from contextlib import contextmanager, asynccontextmanager
from collections import Counter, defaultdict
import asyncio
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import uuid
from citationclaw.core.ecosystem_io import sanitize_metadata
from citationclaw.core.document_schema import stable_id

LAYERS = {"L1", "L2", "L3", "L4", "L5", "failure"}


class SharedCache:
    def __init__(self, root, *, enabled=True, clock=time.time):
        self.root = Path(root).resolve()
        self.enabled, self.clock = enabled, clock
        self.stats = defaultdict(Counter)
        self.events = []
        if enabled:
            (self.root / "blobs").mkdir(parents=True, exist_ok=True)
            try:
                with self.connection() as db:
                    db.executescript('''
                CREATE TABLE IF NOT EXISTS entries(
                  layer TEXT NOT NULL, key TEXT NOT NULL, schema TEXT NOT NULL,
                  path TEXT NOT NULL, digest TEXT NOT NULL, size INTEGER NOT NULL,
                  created REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL,
                  PRIMARY KEY(layer,key));
                CREATE TABLE IF NOT EXISTS leases(key TEXT PRIMARY KEY, owner TEXT NOT NULL, expires REAL NOT NULL);
                    ''')
                    if db.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                        raise sqlite3.DatabaseError('SQLite integrity check failed')
            except sqlite3.DatabaseError as error:
                # Preserve a damaged index and its files. This task can still run
                # without caching; recovery uses a new root, never destructive reset.
                if isinstance(error,sqlite3.OperationalError) and 'locked' in str(error).lower():raise
                self.enabled=False
                self._event('index','index.sqlite3','corrupt_disabled')
                self.events[-1]['error']={'type':type(error).__name__,'message':str(error)}

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.root / "index.sqlite3", timeout=10)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA busy_timeout=10000")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def _event(self, layer, key, status):
        self.stats[layer][status] += 1
        self.events.append({"layer": layer, "key": key, "status": status, "timestamp": self.clock()})

    def has_entry(self, layer, key, *, schema):
        """Index-only planning hint. Fetch still checks payload integrity and records metrics."""
        if not self.enabled:
            return False
        with self.connection() as db:
            return db.execute("SELECT 1 FROM entries WHERE layer=? AND key=? AND schema=? AND state='ok' AND expires>?",
                              (layer,key,schema,self.clock())).fetchone() is not None

    def get_bytes(self, layer, key, *, schema="v1", refresh=False):
        if not self.enabled:
            self._event(layer, key, "disabled")
            return None
        if refresh:
            self._event(layer, key, "refresh")
            return None
        with self.connection() as db:
            row = db.execute("SELECT schema,path,digest,size,expires,state FROM entries WHERE layer=? AND key=?", (layer,key)).fetchone()
        if not row:
            self._event(layer, key, "miss")
            return None
        stored_schema, filename, digest, size, expires, state = row
        status = "invalidated" if stored_schema != schema or state != "ok" else "expired" if expires <= self.clock() else None
        if status:
            self._event(layer, key, status)
            return None
        try:
            path = (self.root / filename).resolve()
            if not path.is_relative_to(self.root / "blobs") or path.stat().st_size != size:
                raise ValueError("Invalid cache blob path or size")
            payload = path.read_bytes()
            if hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError("Cache blob content hash differs")
        except (OSError, ValueError):
            with self.connection() as db:
                db.execute("UPDATE entries SET state='corrupt' WHERE layer=? AND key=?", (layer,key))
            self._event(layer, key, "corrupt")
            return None
        self._event(layer, key, "hit")
        return payload

    def get(self, layer, key, *, schema="v1", refresh=False):
        payload = self.get_bytes(layer, key, schema=schema, refresh=refresh)
        if payload is None:
            return None
        try:
            value=json.loads(payload)
            if not isinstance(value,dict):raise ValueError('Cache entries must be JSON objects')
            return value
        except (ValueError, UnicodeError):
            self.invalidate(layer, key)
            self.stats[layer]['hit']-=1
            self._event(layer, key, "corrupt")
            self.events[-1]['detail']='invalid_json'
            return None

    def put_bytes(self, layer, key, payload, *, ttl=86400, schema="v1"):
        if layer not in LAYERS or ttl <= 0:
            raise ValueError("Invalid cache layer or TTL")
        if not self.enabled:
            return False
        digest = hashlib.sha256(payload).hexdigest()
        folder = self.root / "blobs" / layer
        folder.mkdir(exist_ok=True)
        filename = folder / (digest + "_" + uuid.uuid4().hex + ".blob")
        fd, temporary = tempfile.mkstemp(dir=folder, suffix=".tmp")
        try:
            with os.fdopen(fd,"wb") as stream:
                stream.write(payload); stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary,filename)
            stamp = self.clock()
            with self.connection() as db:
                db.execute("INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?,?,?,?,?)", (
                    layer,key,schema,filename.relative_to(self.root).as_posix(),digest,len(payload),stamp,stamp+ttl,"ok"))
        finally:
            if Path(temporary).exists():
                Path(temporary).unlink()
        self._event(layer,key,"write")
        return True

    def put(self, layer, key, value, **kwargs):
        data = json.dumps(sanitize_metadata(value),ensure_ascii=False,sort_keys=True).encode()
        return self.put_bytes(layer,key,data,**kwargs)

    def invalidate(self, layer, key):
        if self.enabled:
            with self.connection() as db:
                db.execute("UPDATE entries SET state='invalidated' WHERE layer=? AND key=?",(layer,key))

    def failure(self, key):
        return self.get("failure",key,schema="bounded_failure_v1")

    def record_failure(self, key, details, *, retryable=None, ttl=30):
        # Separate technical failures never become a successful empty result.
        if retryable is None:
            status=details.get('http_status')
            reason=details.get('failure_status')
            retryable=not (status in {400,401,402,403,404,405,410,422,451} or
                reason in {'invalid_url','restricted','not_configured','content_type_mismatch','too_large','unavailable'} or
                details.get('type') in {'ValueError','TypeError','FileNotFoundError','PermissionError'})
        old = self.failure(key) or {}
        self.put("failure",key,{"status":"failed","error":details,"retryable":retryable,
            "attempts":min(old.get("attempts",0)+1,10),"retry_after":self.clock()+min(max(ttl,1),300)},
            ttl=min(max(ttl,1),300),schema="bounded_failure_v1")

    def clear_failure(self,key):
        self.invalidate("failure",key)

    def _lock(self,key,owner,seconds):
        if not self.enabled:
            return True
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM leases WHERE key=? AND expires<=?",(key,self.clock()))
            return bool(db.execute("INSERT OR IGNORE INTO leases VALUES(?,?,?)",(key,owner,self.clock()+seconds)).rowcount)

    def _release(self,key,owner):
        if self.enabled:
            with self.connection() as db:
                db.execute("DELETE FROM leases WHERE key=? AND owner=?",(key,owner))

    @asynccontextmanager
    async def lease(self,key,*,wait=30,seconds=120):
        owner=uuid.uuid4().hex;start=time.monotonic()
        while not self._lock(key,owner,seconds):
            if time.monotonic()-start>=wait:
                raise TimeoutError("Shared cache lease wait exceeded")
            await asyncio.sleep(.02)
        async def heartbeat():
            while self.enabled:
                await asyncio.sleep(min(seconds/3,5))
                with self.connection() as db:
                    db.execute("UPDATE leases SET expires=? WHERE key=? AND owner=?",(self.clock()+seconds,key,owner))
        task=asyncio.create_task(heartbeat()) if self.enabled else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                try:await task
                except asyncio.CancelledError:pass
            self._release(key,owner)

    @contextmanager
    def sync_lease(self,key,*,wait=30,seconds=120):
        owner=uuid.uuid4().hex;start=time.monotonic()
        while not self._lock(key,owner,seconds):
            if time.monotonic()-start>=wait:raise TimeoutError("Parse cache lease wait exceeded")
            time.sleep(.02)
        try:yield
        finally:self._release(key,owner)

    def metrics(self):
        result={}
        for level,counts in self.stats.items():
            denominator=sum(counts.get(k,0) for k in ("hit","miss","expired","invalidated","corrupt","refresh","disabled"))
            result[level]={**counts,"lookup_count":denominator,"hit_rate":counts["hit"]/denominator if denominator else None}
        return {"levels":result,"denominator_definition":"Each get_bytes call: hit+miss+expired+invalidated+corrupt+refresh+disabled; writes excluded. Double-check lookups under leases are included."}
