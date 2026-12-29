from types import SimpleNamespace

import pytest

from subliminal_patch import core
from subliminal_patch.variants import ForcedVariants, fingerprint
from subzero.language import Language


def candidate(provider, text, number=1, start=1):
    content = f"{number}\n00:00:0{start},000 --> 00:00:05,000\n{text}\n".encode()
    return SimpleNamespace(language=Language('deu', forced=True), provider_name=provider, id=str(number),
                           get_modified_content=lambda **kwargs: content)


@pytest.mark.parametrize('stem', ['Föhn.ÄÖ (2026)', 'Föhn.S01E01'])
def test_save_and_strict_rescan(tmp_path, stem):
    video = tmp_path / (stem + '.mkv')
    video.touch()
    variants = ForcedVariants(video, 'de')
    assert variants.save(candidate('OpenSubtitles', '[Einblendung]'))
    assert variants.save(candidate('../SubDL', 'Anderer Text'))
    for wrong in ['0.Bazarr1-X', '.Bazarr3-X', '.SubDL', '.Bazarr1-A.extra']:
        (tmp_path / f'{stem}{wrong}.de.forced.srt').touch()
    found = core._search_external_subtitles(str(video))
    assert set(found) == {f'{stem}.Bazarr1-OpenSubtitles.de.forced.srt', f'{stem}.Bazarr2-SubDL.de.forced.srt'}
    assert all(lang.alpha3 == 'deu' and lang.forced and not lang.hi for lang in found.values())
    assert ForcedVariants(video, 'de').full
    assert not variants.save(candidate('Extra', 'Third'))


def test_indexed_single_language_sidecar_with_dotted_stem(tmp_path):
    video = tmp_path / 'Test.Series.S01E01.mkv'
    video.touch()
    legacy = video.with_suffix('.forced.srt')
    original = candidate('A', 'Original').get_modified_content()
    legacy.write_bytes(original)
    scanned = core._search_external_subtitles(str(video), languages={Language('deu')}, only_one=True)
    assert scanned[legacy.name] == Language('deu', forced=True)
    assert not ForcedVariants(video, 'de').paths  # no language assignment without the index
    pair = ForcedVariants(video, 'de', existing=[legacy])
    assert not pair.save(candidate('B', 'Original'))
    assert pair.save(candidate('B', 'Other'))
    assert legacy.read_bytes() == original and pair.full
    assert (tmp_path / 'Test.Series.S01E01.Bazarr2-B.de.forced.srt').exists()


def test_forced_normalization_preserves_shared_language(tmp_path):
    sub = candidate('A', 'Original')
    provider_language = sub.language
    provider_language.hi = True
    assert ForcedVariants(tmp_path / 'Film.mkv', 'de').save(sub)
    assert sub.language.forced and not sub.language.hi
    assert provider_language.hi


def test_fingerprint_preserves_absolute_timing_and_text():
    original = candidate('a', 'Ein  Text').get_modified_content()
    other = candidate('b', ' Ein Text ', 29).get_modified_content()
    assert fingerprint(original)
    assert fingerprint(original) == fingerprint(b'\xef\xbb\xbf' + other.replace(b'\n', b'\r\n'))
    assert fingerprint(original) != fingerprint(candidate('a', 'Ein Text', start=2).get_modified_content())
    assert fingerprint(original) != fingerprint(candidate('a', 'Anders').get_modified_content())
    assert not fingerprint(b'broken')


def test_atomic_replace_and_concurrent_search(tmp_path, monkeypatch):
    video = tmp_path / 'Film.mkv'
    video.touch()
    first = ForcedVariants(video, 'de')
    stale = ForcedVariants(video, 'de')
    assert first.save(candidate('A', 'Original'))
    assert not stale.save(candidate('B', 'Original'))
    assert first.save(candidate('B', 'Other'))
    assert not stale.save(candidate('C', 'Third'))
    target = tmp_path / 'Film.Bazarr1-A.de.forced.srt'
    original = {p: p.read_bytes() for p in tmp_path.iterdir()}
    replace = ForcedVariants(video, 'de', replace=target)
    stale = ForcedVariants(video, 'de', replace=target)

    def fail(*args):
        raise OSError('Disk full')

    with monkeypatch.context() as patch:
        patch.setattr('os.replace', fail)
        with pytest.raises(OSError):
            replace.save(candidate('C', 'Better'))
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == original
    assert replace.save(candidate('C', 'Better'))
    assert not stale.save(candidate('D', 'Late'))
    assert b'Better' in target.read_bytes()
    assert not list(tmp_path.glob('*.lock'))


def test_invalid_or_unrelated_paths_cannot_be_replaced(tmp_path):
    video = tmp_path / 'Series.S01E01.mkv'
    neighbor = tmp_path / 'Series.S01E010.de.forced.srt'
    neighbor.write_bytes(candidate('A', 'Neighbor').get_modified_content())
    with pytest.raises(ValueError):
        ForcedVariants(video, 'de', existing=[neighbor], replace=neighbor)
    with pytest.raises(ValueError):
        ForcedVariants(video, '../de')
    broken = tmp_path / 'Series.S01E01.Bazarr1-A.de.forced.srt'
    broken.write_bytes(b'unknown')
    assert not ForcedVariants(video, 'de').save(candidate('A', 'Do not overwrite'))
    assert broken.read_bytes() == b'unknown'
