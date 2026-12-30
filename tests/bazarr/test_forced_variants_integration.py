"""Offline movie/episode integration with the real scanner, SQLite, scoring loop and history."""
from importlib import import_module
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import app.database as db
import radarr.history
import sonarr.history
from api import utils
from app.config import settings
from sqlalchemy import select
from sqlalchemy.orm import Session
from subliminal_patch import core
from subzero.language import Language
from subtitles import download, manual, pool, processing, upgrade, variants, wanted_state
from subtitles.indexer import movies, series
from subtitles.indexer.profile_requirements import calculate_enhanced_missing_subtitles
from subtitles.tools import delete


def make_sub(provider, number, text, score=90, forced=True):
    data = f'{number}\r\n00:00:01,000 --> 00:00:03,000\r\n{text}\r\n'.encode()
    return SimpleNamespace(provider_name=provider, id=str(number), language=Language('deu', forced=forced),
                           matches={'series', 'season', 'episode', 'title'}, score=score,
                           hearing_impaired_verifiable=False, hearing_impaired=False, hash_verifiable=True,
                           uploader=None, release_info='Synthetic', is_valid=lambda: True, format='srt',
                           get_modified_content=lambda **kwargs: data)


class FakePool:
    providers = ['a', 'b']
    download_best_subtitles = core.SZProviderPool.download_best_subtitles

    def __init__(self):
        self.results = []
        self.listed = 0
        self.downloads = []

    def list_subtitles(self, video, languages):
        assert languages == {Language('deu', forced=True)}
        self.listed += 1
        return self.results

    def download_subtitle(self, subtitle):
        self.downloads.append((subtitle.provider_name, subtitle.id))
        return subtitle.provider_name != 'failed'


@pytest.fixture
def variant_session(memory_session):
    # Bind to this connection so Wanted's nested transaction shares the full application schema.
    with Session(bind=memory_session.connection(), join_transaction_mode="create_savepoint") as session:
        yield session


@pytest.fixture(params=['movie', 'series'])
def media(request, tmp_path, monkeypatch, variant_session):
    session = variant_session
    session.add(db.TableLanguagesProfiles(profileId=7, name='Synthetic', items='[]'))
    session.flush()
    episode = request.param == 'series'
    path = tmp_path / ('Prüfung.S01E01.mkv' if episode else 'Prüfung.2026.mkv')
    path.write_bytes(b'fake container')
    profile = {'items': [{'id': 1, 'language': 'de', 'forced': 'True', 'hi': 'False', 'variant_count': 2}]}
    profile.update(groups=[{'id': 2, 'operator': 'AND', 'items': profile['items']}], cutoff=2)
    if episode:
        session.add(db.TableShows(sonarrSeriesId=1, title='Test', path=str(tmp_path), profileId=7, monitored='True'))
        session.flush()
        session.add(db.TableEpisodes(sonarrSeriesId=1, sonarrEpisodeId=1, episode=1, season=1, title='Test',
                                     path=str(path), audio_language="['German']", monitored='True'))
        indexer = series
        video = core.Episode(str(path), 'Test', 1, 1)
        video.sonarrSeriesId = video.sonarrEpisodeId = 1
        history = db.TableHistory
        scan = series.store_subtitles
        rows = lambda: db.get_subtitles(sonarr_episode_id=1)
        log = lambda event, result: sonarr.history.history_log(event, 1, 1, result)
        upgrades = upgrade.get_upgradable_episode_subtitles
    else:
        session.add(db.TableMovies(radarrId=1, title='Test', tmdbId='1', path=str(path), profileId=7,
                                   audio_language="['German']", monitored='True'))
        indexer = movies
        video = core.Movie(str(path), 'Test')
        video.radarrId = 1
        history = db.TableHistoryMovie
        scan = movies.store_subtitles_movie
        rows = lambda: db.get_subtitles(radarr_id=1)
        log = lambda event, result: radarr.history.history_log_movie(event, 1, result)
        upgrades = upgrade.get_upgradable_movies_subtitles
    session.flush()
    video.original_path = str(path)
    video.subtitle_languages = {Language('deu', forced=True)}
    fake = FakePool()
    for module in (db, indexer, wanted_state, variants, download, processing, radarr.history, sonarr.history,
                   upgrade, delete, manual):
        monkeypatch.setattr(module, 'database', session)
        if hasattr(module, 'event_stream'):
            monkeypatch.setattr(module, 'event_stream', Mock())
    for module in (indexer, download, manual, utils, upgrade):
        monkeypatch.setattr(module, 'get_profiles_list', lambda *args, **kw: profile)
    for module in (download, manual):
        monkeypatch.setattr(module, 'get_video', lambda *args, **kw: video)
        monkeypatch.setattr(module, '_get_pool', lambda *args: fake)
        monkeypatch.setattr(module, 'subliminal', Mock())
    for module in (processing, delete):
        for name in ('notify_sonarr', 'notify_radarr', 'call_external_webhook'):
            monkeypatch.setattr(module, name, Mock())
    monkeypatch.setattr(processing, 'event_tracker', Mock())
    monkeypatch.setattr(pool, '_update_pool', Mock())
    monkeypatch.setattr(download, '_get_embedded_pool', Mock(side_effect=AssertionError))
    monkeypatch.setattr(utils, 'get_desired_languages', lambda profile_id: ['de'])
    monkeypatch.setattr(indexer, 'embedded_subs_reader', lambda *a, **kw: [(0, 'deu', True, False, 'pgs')])
    monkeypatch.setattr(core, 'compute_score', lambda matches, s, *args: (s.score, s.score))
    for key, value in dict(use_embedded_subs=True, ignore_pgs_subs=False, subfolder='current', single_language=True,
                           minimum_score=10, minimum_score_movie=10, use_postprocessing=False, upgrade_subs=True,
                           upgrade_manual=True, use_plex=False, use_jellyfin=False).items():
        monkeypatch.setattr(settings.general, key, value)
    monkeypatch.setattr(settings.subsync, 'use_subsync', False)
    monkeypatch.setattr(settings.embeddedsubtitles, 'prefer_embedded', True)
    scan(1, use_cache=False)

    def search(results, replace=None):
        fake.results = results
        saved = list(download.generate_subtitles(str(path), [('de', 'False', 'True')], 'German', None,
                                                  'Test', request.param, 7, is_upgrade=bool(replace),
                                                  previous_subtitles_to_delete=replace,
                                                  forced_minimum_score=90 if replace else None,
                                                  fallback_allowed=True))
        for result in saved:
            log(3 if replace else 1, result)
        scan(1, use_cache=False)
        return saved

    def manual_save(sub, replace_id=None):
        monkeypatch.setattr(manual.subtitle_cache, 'get', lambda key: sub)
        result = manual.manual_download_subtitle(str(path), 'German', 'False', 'True', 'key', sub.provider_name,
                                                None, 'Test', request.param, 'True', 7, replace_id=replace_id)
        if not isinstance(result, str):
            log(2, result)
            scan(1)
        return result

    return SimpleNamespace(path=path, kind=request.param, profile=profile, rows=rows, scan=scan, fake=fake,
                           search=search, manual=manual_save, upgrades=upgrades,
                           history=lambda: session.scalars(select(history).order_by(history.id)).all(),
                           progress=lambda: utils.forced_variant_progress(7, rows(), [])[0]['ids'],
                           wanted=lambda: wanted_state.get_missing_languages(request.param, 1))


def test_external_pair_despite_pgs_and_duplicate_then_idempotent(media):
    assert media.wanted() == ['de:forced']
    assert media.progress() == []
    wrong_episode = make_sub('a', 22, 'Wrong', 110)
    wrong_episode.matches = {'title'}
    candidates = [make_sub('embeddedsubtitles', 4, 'Embedded', 120), make_sub('a', 0, 'Full', 120, False),
                  make_sub('a', 1, '[Schild]', 99), make_sub('a', 2, 'Alternate', 98),
                  make_sub('b', 1, ' [Schild] ', 95), make_sub('b', 2, 'Anders', 93)]
    if media.kind == 'series':
        candidates.insert(0, wrong_episode)
    assert len(media.search(candidates)) == 2
    assert media.fake.downloads == [('a', '1'), ('b', '1'), ('b', '2')]
    assert len(media.rows()) == 3 and all(s['forced'] and not s['hi'] for s in media.rows())
    assert len(media.progress()) == 2
    assert media.wanted() == []
    assert media.search(candidates) == []
    assert media.fake.listed == 1
    assert [row.provider for row in media.history()] == ['a', 'b']
    assert media.path.read_bytes() == b'fake container'


def test_invalid_and_remapped_full_results_are_not_used(media, monkeypatch):
    bad = make_sub('a', 1, 'Invalid')
    bad.get_modified_content = Mock(side_effect=UnicodeError('bad encoding'))
    blacklist = Mock()
    monkeypatch.setattr(download, 'blacklist_subtitle', blacklist)
    remapped = make_sub('b', 1, 'Complete dialogue', forced=False)
    core._LanguageEquals([(Language('deu'), Language('deu', forced=True))]).update_subtitle(remapped)
    assert len(media.search([remapped, bad, make_sub('a', 2, 'Suitable')])) == 1
    assert media.fake.downloads == [('a', '1'), ('a', '2')]
    blacklist.assert_called_once()
    assert media.wanted() == ['de:forced']


def test_profile_switch_keeps_embedded_track_and_recalculates(media):
    for count, wanted in [(1, []), (2, ['de:forced']), (1, [])]:
        media.profile['items'][0]['variant_count'] = count
        media.scan(1)
        assert media.wanted() == wanted
        assert [row['embedded_track_id'] for row in media.rows()] == [0]


def test_partial_retry_ignores_known_ids_and_allows_same_provider(media):
    first = make_sub('a', 1, 'Original')
    assert len(media.search([first, make_sub('b', 0, 'Low', 1)])) == 1
    path = Path(first.storage_path)
    original = path.read_bytes()
    assert media.wanted() == ['de:forced'] and len(media.progress()) == 1
    assert len(media.search([first, make_sub('failed', 1, 'Failed'), make_sub('a', 2, 'Other')])) == 1
    assert media.fake.downloads == [('a', '1'), ('failed', '1'), ('a', '2')]
    assert path.read_bytes() == original and media.wanted() == []
    media.profile['items'][0]['variant_count'] = 1
    media.scan(1)
    assert len(media.rows()) == 3 and media.wanted() == []


def test_wanted_retries_only_the_open_slot(media, monkeypatch, variant_session):
    episode = media.kind == 'series'
    module = import_module('subtitles.wanted.series' if episode else 'subtitles.wanted.movies')
    monkeypatch.setattr(module, 'database', variant_session)
    monkeypatch.setattr(module, 'event_stream', Mock())
    monkeypatch.setattr(module, 'send_notifications' if episode else 'send_notifications_movie', Mock())
    run = module._wanted_episode if episode else module._wanted_movie
    item = SimpleNamespace(sonarrSeriesId=1, sonarrEpisodeId=1, radarrId=1, path=str(media.path), profileId=7,
                           audio_language="['German']", sceneName=None, title='Test')
    media.fake.results = [make_sub('a', 1, 'First')]
    run(item, media.fake.providers)
    assert media.wanted() == ['de:forced']
    attempt = variant_session.scalars(select(db.TableFailedSubtitleAttempts)).one()
    assert attempt.language == 'de:forced'
    media.fake.results.append(make_sub('b', 1, 'Second'))
    policy = dict(initial_search_cutoff=attempt.initial_attempt_at + 1,
                  latest_search_cutoff=attempt.latest_attempt_at - 1, delay=timedelta(days=1), delta=timedelta(days=2))
    run(item, media.fake.providers, adaptive_search_policy=policy)
    assert media.fake.listed == 1
    policy['latest_search_cutoff'] = attempt.latest_attempt_at + 1
    run(item, media.fake.providers, adaptive_search_policy=policy)
    assert media.wanted() == []
    run(item, media.fake.providers)
    assert len(media.history()) == 2 and media.fake.downloads == [('a', '1'), ('b', '1')]


def test_manual_api_passes_only_the_selected_id(media, api_client, api_key, monkeypatch):
    episode = media.kind == 'series'
    resource = 'episodes' if episode else 'movies'
    module = import_module(f'api.providers.providers_{resource}')
    job = Mock()
    prefix = 'episode' if episode else 'movie'
    monkeypatch.setattr(module, f'{prefix}_manually_download_specific_subtitle', job)
    data = {'seriesid': 1, 'episodeid': 1} if episode else {'radarrid': 1}
    data.update(hi='False', forced='True', original_format='False', provider='a', subtitle='cached')
    for target in (None, 42):
        if target:
            data.update(replace_id=target)
        response = api_client.post(f'/api/providers/{resource}', data=data, headers={'X-API-KEY': api_key})
        assert response.status_code == 204
        assert job.call_args.kwargs['replace_id'] == target


def test_upgrade_retains_both_paths_after_reducing_variant_count(media):
    first = Path(media.manual(make_sub('a', 1, 'First')).subs_path)
    second = Path(media.manual(make_sub('b', 2, 'Second')).subs_path)
    before = second.read_bytes()
    media.profile['items'][0]['variant_count'] = 1
    assert len(media.search([make_sub('c', 4, 'Better', 98)], replace=str(first))) == 1
    assert b'Better' in first.read_bytes()
    assert second.read_bytes() == before


def test_manual_upgrade_and_delete_one_path(media):
    one = make_sub('a', 1, 'First')
    two = make_sub('b', 2, 'Second')
    a = Path(media.manual(one).subs_path)
    b = Path(media.manual(two).subs_path)
    before = b.read_bytes()
    target = next(row['id'] for row in media.rows() if row['path'] == str(a))
    assert isinstance(media.manual(make_sub('b', 3, 'Third')), str)
    assert isinstance(media.manual(make_sub('b', 3, 'Third'), 999), str)
    assert isinstance(media.manual(make_sub('b', 3, 'Third', forced=False), target), str)
    assert isinstance(media.manual(make_sub('b', 99, 'Second'), target), str)
    assert not isinstance(media.manual(make_sub('b', 3, 'Third'), target), str)
    assert b'Third' in a.read_bytes() and b.read_bytes() == before
    assert set(media.upgrades()) == {2, 3}
    assert len(media.search([make_sub('c', 4, 'Better', 98)], replace=str(a))) == 1
    assert b'Better' in a.read_bytes() and b.read_bytes() == before
    assert set(media.upgrades()) == {2, 4}
    assert delete.delete_subtitles(media.kind, 'de', True, False, str(media.path), str(a),
                                    sonarr_series_id=1, sonarr_episode_id=1, radarr_id=1)
    assert not a.exists() and b.read_bytes() == before
    assert set(media.upgrades()) == {2}
    assert media.wanted() == ['de:forced']


def test_single_language_search_and_detail_endpoints(media, monkeypatch, variant_session, api_client, api_key):
    episode = media.kind == 'series'
    resource = 'episodes' if episode else 'movies'
    module = import_module(f'subtitles.mass_download.{"series" if episode else "movies"}')
    for imported in (module, import_module(f'api.{resource}.{resource}'), import_module(f'api.{resource}.history')):
        monkeypatch.setattr(imported, 'database', variant_session)
    monkeypatch.setattr(module, 'jobs_queue', Mock())
    monkeypatch.setattr(module, 'send_notifications' if episode else 'send_notifications_movie', Mock())
    media.fake.results = [make_sub('a', 1, 'First'), make_sub('b', 1, 'Second')]
    if episode:
        module.episode_download_specific_subtitles(1, 1, 'de', 'False', 'True', job_id=1)
    else:
        module.movie_download_specific_subtitles(1, 'de', 'False', 'True', job_id=1)
    assert len(media.history()) == 2
    headers = {'X-API-KEY': api_key}
    params = {'episodeid[]' if episode else 'radarrid[]': 1}
    details = api_client.get(f'/api/{resource}', query_string=params, headers=headers).json['data'][0]
    assert details['forced_variants'] == [{'code2': 'de', 'ids': media.progress()}]
    assert not details['missing_subtitles']
    history = api_client.get(f'/api/{resource}/history', headers=headers).json['data']
    assert len({item['subtitles_path'] for item in history if item['upgradable']}) == 2


def test_duplicate_is_not_downloaded_again_and_attempts_are_bounded(media):
    first = make_sub('a', 1, 'Original')
    copy = make_sub('b', 2, 'Original')
    media.search([first, copy])
    assert media.wanted() == ['de:forced']
    media.fake.downloads.clear()
    media.search([first, copy] + [make_sub('failed', n, 'Unavailable') for n in range(50)])
    assert media.fake.downloads == [('failed', str(n)) for n in range(10)]
    assert len(media.history()) == 1


def test_relative_folder_and_legacy_sidecar(media, monkeypatch):
    legacy = media.path.with_suffix('.de.forced.srt')
    contents = make_sub('legacy', 1, 'First').get_modified_content()
    legacy.write_bytes(contents)
    monkeypatch.setattr(settings.general, 'subfolder', 'relative')
    monkeypatch.setattr(settings.general, 'subfolder_custom', 'Subs')
    media.scan(1)
    assert len(media.progress()) == 1
    media.search([make_sub('a', 2, 'First'), make_sub('b', 3, 'Other')])
    assert len(media.progress()) == 2 and media.wanted() == []
    assert legacy.read_bytes() == contents
    assert len(list((media.path.parent / 'Subs').glob('*.Bazarr2-b.de.forced.srt'))) == 1
    monkeypatch.setattr(settings.general, 'subfolder_custom', '../elsewhere')
    with pytest.raises(ValueError):
        variants._checked_folder(media.path)


def test_legacy_and_language_equals_only_count_distinct_forced_srt(tmp_path):
    item = {'language': 'de', 'forced': 'True', 'hi': 'False', 'variant_count': 2, 'audio_only_include': 'True'}
    equals = core._LanguageEquals([(Language('fra', forced=True), Language('deu', forced=True))])
    files = []
    for code, suffix, text in [('de', 'srt', 'Original'), ('fr', 'srt', 'Original'), ('de', 'ass', 'Other')]:
        path = tmp_path / f'Movie.{code}.forced.{suffix}'
        path.write_bytes(make_sub('a', 1, text).get_modified_content())
        files.append(dict(path=str(path), code2=code, forced=True))
    groups = [{'id': 1, 'items': [item], 'operator': 'AND'}]
    for match, expected in [(False, []), (True, ['de:forced'])]:
        assert calculate_enhanced_missing_subtitles(groups, 1, files, lambda _: match, equals) == expected
    Path(files[1]['path']).write_bytes(make_sub('b', 2, 'Different').get_modified_content())
    assert calculate_enhanced_missing_subtitles(groups, 1, files, lambda _: True, equals) == []
