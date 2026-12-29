"""Connect the profile and indexed subtitle identities to a single provider search."""
import sys
from pathlib import Path

from subliminal_patch import core
from subliminal_patch.variants import ForcedVariants
from subzero.language import m49_basename

from app.config import get_array_from, settings
from app.database import TableHistory, TableHistoryMovie, database, get_subtitles, select
from languages.custom_lang import CustomLanguage
from utilities.helper import get_subtitle_destination_folder, get_target_folder
from utilities.path_mappings import path_mappings
from .indexer.profile_requirements import variant_files, wants_pair
from .pool import get_language_equals


def pair_code(profile, language):
    if not isinstance(profile, dict) or not language.forced:
        return None
    for item in profile.get('items') or []:
        if wants_pair(item):
            custom = CustomLanguage.from_value(language, 'language')
            code = custom.alpha2 if custom else language.alpha2
            if item.get('language') == code:
                return code
    return None


def _checked_folder(video_path):
    custom = get_subtitle_destination_folder()
    if not custom:
        return None
    if settings.general.subfolder == 'relative':
        base = Path(video_path).resolve().parent
        if Path(custom).is_absolute() or not (base / custom).resolve().is_relative_to(base):
            raise ValueError('Relative subtitle folder must stay inside the video folder')
    elif settings.general.subfolder != 'absolute' or not Path(custom).is_absolute():
        raise ValueError('Invalid absolute subtitle folder')
    folder = get_target_folder(video_path)
    if not folder:
        raise OSError('Configured subtitle folder is not available')
    return folder


def variant_search(video, media_type, language, code, replace_path=None, replace_id=None):
    """Resolve replacements from this media's index only. Never accept a path from the client."""
    episode = media_type == 'series'
    if episode:
        subtitles = get_subtitles(sonarr_episode_id=video.sonarrEpisodeId)
        history = TableHistory
        media = history.sonarrEpisodeId == video.sonarrEpisodeId
        reverse = path_mappings.path_replace_reverse
    else:
        subtitles = get_subtitles(radarr_id=video.radarrId)
        history = TableHistoryMovie
        media = history.radarrId == video.radarrId
        reverse = path_mappings.path_replace_reverse_movie

    files = variant_files(code, subtitles, core._LanguageEquals(get_language_equals()))
    if replace_id is not None:
        replace_path = next((sub['path'] for sub in files if sub['id'] == replace_id), None)
        if not replace_path or len(files) < 2:
            raise ValueError('The selected forced subtitle has changed. Refresh and search again.')
    if replace_path and not any(Path(sub['path']) == Path(replace_path) for sub in files):
        raise ValueError('The selected subtitle is no longer available.')

    paths = [reverse(sub['path']) for sub in files]
    known = set()
    if paths:
        rows = database.execute(select(history.provider, history.subs_id)
                                .where(media, history.video_path == reverse(video.original_path),
                                       history.subtitles_path.in_(paths), history.language == f'{code}:forced',
                                       history.action.in_([1, 2, 3])))
        known = {(row.provider.casefold(), str(row.subs_id)) for row in rows if row.provider and row.subs_id}

    folder = _checked_folder(video.original_path)
    tag = m49_basename(language) if settings.general.use_m49_language_tag else str(language.basename)
    chmod = int(settings.general.chmod, 8) if not sys.platform.startswith('win') and settings.general.chmod_enabled else None
    return ForcedVariants(video.original_path, tag, directory=folder, existing=[sub['path'] for sub in files],
                          known=known, replace=replace_path, mods=get_array_from(settings.general.subzero_mods),
                          chmod=chmod)
