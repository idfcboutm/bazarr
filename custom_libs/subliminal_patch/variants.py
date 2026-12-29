"""Sidecars for an explicitly requested pair of external forced subtitles."""
import hashlib
import logging
import os
import re
import stat
import tempfile
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
from threading import Lock

import srt
from charset_normalizer import from_bytes
from subzero.language import Language

# Only this component may be inserted immediately before the language tag.
MARKER = re.compile(r'\.Bazarr([12])-([A-Za-z0-9_-]{1,40})$')
MAX_ATTEMPTS = 10
MAX_BYTES = 8 * 1024 * 1024

# Remember copies that were rejected and therefore never recorded in history.
# Reconsider them if the matching file has since been removed or changed.
_copies = OrderedDict()
_copies_lock = Lock()


def fingerprint(content):
    """Compare rendered cues including absolute times: a shifted track may fix sync."""
    if not content or len(content) > MAX_BYTES:
        return None
    try:
        text = content.decode('utf-8-sig')
    except UnicodeError:
        detected = from_bytes(content).best()
        if detected is None:
            return None
        text = str(detected).lstrip('\ufeff')
    digest = hashlib.sha256()
    count = 0
    try:
        for cue in srt.parse(text):
            body = ' '.join(cue.content.split())
            if not body or cue.start >= cue.end:
                return None
            digest.update(f'{cue.start}\t{cue.end}\t{body}\n'.encode())
            count += 1
    except (srt.SRTParseError, ValueError, OverflowError):
        return None
    return digest.digest() if count else None


@lru_cache(maxsize=8192)
def _read(path, size, modified, changed, inode):
    with path.open('rb') as stream:
        return fingerprint(stream.read(MAX_BYTES + 1))


def file_fingerprint(path):
    path = Path(path)
    try:
        info = path.lstat()
        if stat.S_ISREG(info.st_mode) and 0 < info.st_size <= MAX_BYTES:
            return _read(path, info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
    except OSError:
        logging.debug('Could not read forced subtitles %s', path)
    return None


def explicit_forced(subtitle):
    return (subtitle.language.forced and getattr(subtitle, 'original_forced', True)
            and subtitle.provider_name not in ('embeddedsubtitles', 'whisperai'))


class ForcedVariants:
    """One bounded search. Recheck disk under a short lock when publishing each file."""

    def __init__(self, video, tag, directory=None, existing=(), known=(), replace=None, mods=None, chmod=None):
        self.video = Path(video).absolute()
        self.directory = Path(directory).absolute() if directory else self.video.parent
        self.tag = tag
        if not re.fullmatch(r'[a-zA-Z0-9_-]+', tag) or not self.directory.is_dir():
            raise ValueError('Invalid forced subtitle destination')
        self.existing = {Path(p).absolute() for p in existing}
        self.replace = Path(replace).absolute() if replace else None
        self.mods = mods
        self.chmod = chmod
        self.known = set(known)
        self.providers = {provider for provider, _ in self.known}
        self.prepared = {}
        self.decode_errors = []
        self.paths = self._scan()
        self.original = self.paths.get(self.replace)
        if self.replace and not self.original:
            raise ValueError('Replacement must be a current external forced subtitle')
        for path in self.paths:
            marker = self._marker(path)
            if marker:
                self.providers.add(marker[2].casefold())

    @staticmethod
    def _marker(path):
        return MARKER.search(path.name.rsplit('.', 3)[0])

    def _scan(self):
        paths = {}
        # The index also supplies legacy names and configured language equivalents.
        for folder in {self.directory, self.video.parent}:
            for path in folder.iterdir():
                if not path.name.lower().endswith('.forced.srt'):
                    continue
                # With Single Language the entire dotted stem precedes ".forced.srt".
                # Only the index can assign a language to this legacy name.
                root = path.name[:-len('.forced.srt')]
                if root != self.video.stem:
                    root = root.rpartition('.')[0]
                    marker = MARKER.search(root)
                    if marker and root != self.video.stem:
                        root = root[:marker.start()]
                elif path not in self.existing:
                    continue
                if root != self.video.stem:
                    continue
                if path in self.existing or path.name.lower().endswith(f'.{self.tag.lower()}.forced.srt'):
                    value = file_fingerprint(path)
                    if value:
                        paths[path] = value
        return paths

    @property
    def full(self):
        return not self.replace and len(set(self.paths.values())) >= 2

    def candidates(self, scored):
        """Keep score order within each tier, re-evaluating diversity after the first success."""
        needed = 1 if self.replace else 2 - len(set(self.paths.values()))
        deferred = []
        for row in scored:
            if len(self.prepared) >= needed:
                return
            if row[0].provider_name.casefold() in self.providers:
                deferred.append(row)
            else:
                yield row
        for row in deferred:
            if len(self.prepared) >= needed:
                return
            yield row

    def _cache_key(self, subtitle):
        return (self.video, self.tag, subtitle.provider_name.casefold(), str(subtitle.id), str(self.mods))

    def try_id(self, subtitle):
        key = (subtitle.provider_name.casefold(), str(subtitle.id))
        if key in self.known:
            return False
        with _copies_lock:
            if _copies.get(self._cache_key(subtitle)) in self.paths.values():
                return False
        self.known.add(key)
        return True

    def prepare(self, subtitle):
        if not explicit_forced(subtitle):
            return False
        subtitle.mods = self.mods
        # Language Equals and provider results may share a Language object.
        subtitle.language = Language.rebuild(subtitle.language, hi=False)
        content = subtitle.get_modified_content(format='srt')
        value = fingerprint(content)
        if not value:
            return False
        if value in self.paths.values() or any(v == value for v, _ in self.prepared.values()):
            with _copies_lock:
                _copies[self._cache_key(subtitle)] = value
                if len(_copies) > 4096:
                    _copies.popitem(last=False)
            return False
        self.prepared[id(subtitle)] = (value, content)
        self.providers.add(subtitle.provider_name.casefold())
        return True

    def save(self, subtitle):
        if id(subtitle) not in self.prepared and not self.prepare(subtitle):
            return False
        value, content = self.prepared.pop(id(subtitle))
        # Never hold the lock over a provider request. A concurrent search can retry later.
        lock = self.directory / f'.{self.video.stem}.bazarr.lock'
        try:
            lock.touch(exist_ok=False)
        except FileExistsError:
            return False
        try:
            self.paths = self._scan()
            if self.full or value in self.paths.values():
                return False
            if self.replace:
                if self.paths.get(self.replace) != self.original:
                    return False
                target = self.replace
            else:
                used = {marker[1] for path in self.paths if (marker := self._marker(path))}
                slot = 2 if '1' in used or (self.paths and not used) else 1
                provider = re.sub('[^A-Za-z0-9_-]', '', subtitle.provider_name)[:40] or 'Unknown'
                target = self.directory / f'{self.video.stem}.Bazarr{slot}-{provider}.{self.tag}.forced.srt'
                if os.path.lexists(target):
                    return False
            self._publish(target, content)
            self.paths[target] = value
            subtitle.storage_path = str(target)
            return True
        finally:
            lock.unlink()

    def _publish(self, target, content):
        stream = tempfile.NamedTemporaryFile(dir=target.parent, delete=False)
        temp = Path(stream.name)
        try:
            with stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            if self.chmod is not None:
                os.chmod(temp, self.chmod)
            elif os.name != 'nt':
                os.chmod(temp, stat.S_IMODE(target.stat().st_mode) if self.replace else 0o644)
            if self.replace:
                os.replace(temp, target)
            elif os.name == 'nt':
                os.rename(temp, target)  # refuses to overwrite on Windows
            else:
                os.link(temp, target)  # atomic create-only publication
        finally:
            temp.unlink(missing_ok=True)
