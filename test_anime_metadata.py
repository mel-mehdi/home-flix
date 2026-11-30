import unittest
from unittest.mock import patch

from anime_metadata import (
    AniListClient,
    AnimeMetadataClient,
    KitsuClient,
    _normalize_anilist_media,
)
from config import get_embed_sources


class AnimeMetadataTests(unittest.TestCase):
    def test_episode_sources_do_not_hardcode_one_anime(self):
        sources = get_embed_sources('episode', '999999', 2, 9)

        self.assertFalse(any('zorotv.ba' in source for source in sources))

    def test_zoro_episode_lookup_resolves_from_title_metadata(self):
        from media_server import _zoro_episode_embed

        def zoro_response(url, **kwargs):
            response = unittest.mock.Mock(status_code=200)
            response.raise_for_status = lambda: None
            if '/?s=' in url:
                response.text = '<a href="https://zorotv.ba/anime/test-anime-season-2/">Test Anime Season 2</a>'
            elif '/anime/test-anime-season-2/' in url:
                response.text = '<a href="/test-anime-season-2-episode-9-english-subbed/">Episode 9</a>'
            else:
                response.text = '<iframe src="https://zorotv.ba/wp-content/themes/animestream-child/player/?source=blogger&url=test"></iframe>'
            return response

        details = {
            'name': 'Test Anime',
            'original_name': 'Test Anime',
            'genres': [{'id': 16}],
            'original_language': 'ja',
        }
        with patch('media_server._tmdb_details', return_value=details), \
             patch('media_server.cache_manager.get', return_value=None), \
             patch('media_server.cache_manager.set'), \
             patch('media_server.requests.get', side_effect=zoro_response):
            embed = _zoro_episode_embed(999999, 2, 9)

        self.assertIn('zorotv.ba', embed)

    def test_anilist_normalization_does_not_infer_arabic_tracks(self):
        item = _normalize_anilist_media({
            'id': 21,
            'idMal': 21,
            'format': 'TV',
            'status': 'FINISHED',
            'seasonYear': 1999,
            'episodes': 1000,
            'popularity': 100,
            'averageScore': 85,
            'genres': ['Action'],
            'isAdult': False,
            'title': {'romaji': 'One Piece', 'english': 'One Piece', 'native': 'ワンピース'},
            'coverImage': {'large': 'https://example.test/cover.jpg'},
            'bannerImage': None,
            'siteUrl': 'https://anilist.co/anime/21',
        })

        self.assertEqual(item['id'], 21)
        self.assertEqual(item['mal_id'], 21)
        self.assertEqual(item['audio_languages'], [])
        self.assertEqual(item['subtitle_languages'], [])

    def test_anime_metadata_uses_kitsu_when_anilist_has_no_results(self):
        client = AnimeMetadataClient()
        with patch.object(client.anilist, 'search', return_value=[]), \
             patch.object(client.kitsu, 'search', return_value=[{'provider': 'kitsu', 'id': 1}]):
            result = client.search('Naruto', 15)

        self.assertEqual(result['source'], 'kitsu')
        self.assertTrue(result['fallback'])

    def test_anilist_client_can_normalize_graphql_response(self):
        fake = unittest.mock.Mock()
        fake.status_code = 200
        fake.raise_for_status = lambda: None
        fake.json.return_value = {
            'data': {'Page': {'media': [{
                'id': 21,
                'idMal': 21,
                'format': 'TV',
                'status': 'FINISHED',
                'seasonYear': 1999,
                'episodes': 1000,
                'popularity': 100,
                'averageScore': 85,
                'genres': ['Action'],
                'isAdult': False,
                'title': {'romaji': 'One Piece', 'english': 'One Piece', 'native': 'ワンピース'},
                'coverImage': {'large': 'https://example.test/cover.jpg'},
            }]}}
        }

        with patch('anime_metadata.requests.post', return_value=fake):
            results = AniListClient().search('One Piece', 15)

        self.assertEqual(results[0]['anilist_id'], 21)
        self.assertEqual(results[0]['mal_id'], 21)

    def test_kitsu_normalization_has_no_arabic_track_claim(self):
        fake = unittest.mock.Mock()
        fake.status_code = 200
        fake.raise_for_status = lambda: None
        fake.json.return_value = {
            'data': [{
                'id': '1',
                'attributes': {
                    'canonicalTitle': 'Naruto',
                    'titles': {'en': 'Naruto', 'en_jp': 'Naruto', 'ja_jp': 'ナルト'},
                    'slug': 'naruto',
                    'subtype': 'TV',
                    'status': 'finished',
                    'startDate': '2002-10-03',
                    'episodeCount': 220,
                    'averageRating': '84.07',
                    'posterImage': {'large': 'https://example.test/poster.jpg'},
                },
            }]
        }

        with patch('anime_metadata.requests.get', return_value=fake):
            results = KitsuClient().search('Naruto', 15)

        self.assertEqual(results[0]['provider'], 'kitsu')
        self.assertEqual(results[0]['audio_languages'], [])
        self.assertEqual(results[0]['subtitle_languages'], [])
        self.assertEqual(results[0]['language_availability']['arabic_dub'], 'unknown')

    def test_metadata_search_merges_only_on_anilist_id(self):
        client = AnimeMetadataClient()
        anilist_item = _normalize_anilist_media({
            'id': 21,
            'idMal': 21,
            'isAdult': False,
            'title': {'english': 'One Piece'},
        })
        kitsu_item = {
            'provider': 'kitsu',
            'id': 12,
            'kitsu_id': 12,
            'anilist_id': 21,
            'mal_id': 21,
            'providers': ['kitsu'],
            'provider_ids': {'kitsu': 12, 'anilist': 21, 'myanimelist': 21},
        }
        unrelated_kitsu_item = {
            'provider': 'kitsu',
            'id': 99,
            'kitsu_id': 99,
            'anilist_id': None,
            'providers': ['kitsu'],
            'provider_ids': {'kitsu': 99},
        }
        with patch.object(client.anilist, 'search', return_value=[anilist_item]), \
             patch.object(client.kitsu, 'search', return_value=[kitsu_item, unrelated_kitsu_item]):
            result = client.search('One Piece', 10)

        self.assertEqual(len(result['results']), 2)
        merged = result['results'][0]
        self.assertEqual(merged['anilist_id'], 21)
        self.assertEqual(merged['providers'], ['anilist', 'kitsu'])
        self.assertEqual(merged['provider_ids']['kitsu'], 12)

    def test_kitsu_search_reads_explicit_external_id_mappings(self):
        fake = unittest.mock.Mock()
        fake.raise_for_status = lambda: None
        fake.json.return_value = {
            'data': [{
                'id': '12',
                'attributes': {
                    'canonicalTitle': 'One Piece',
                    'titles': {'en': 'One Piece'},
                    'slug': 'one-piece',
                },
                'relationships': {
                    'mappings': {
                        'data': [
                            {'type': 'mappings', 'id': 'm1'},
                            {'type': 'mappings', 'id': 'm2'},
                        ]
                    }
                },
            }],
            'included': [
                {'id': 'm1', 'type': 'mappings', 'attributes': {
                    'externalSite': 'anilist/anime', 'externalId': '21',
                }},
                {'id': 'm2', 'type': 'mappings', 'attributes': {
                    'externalSite': 'myanimelist/anime', 'externalId': '21',
                }},
            ],
        }
        with patch('anime_metadata.cache_manager.get', return_value=None), \
             patch('anime_metadata.cache_manager.set'), \
             patch('anime_metadata.requests.get', return_value=fake):
            results = KitsuClient().search('One Piece', 5)

        self.assertEqual(results[0]['anilist_id'], 21)
        self.assertEqual(results[0]['provider_ids']['kitsu'], 12)
        self.assertEqual(results[0]['provider_ids']['myanimelist'], 21)

    def test_kitsu_episode_roster_is_paged(self):
        def response_for(items):
            fake = unittest.mock.Mock()
            fake.raise_for_status = lambda: None
            fake.json.return_value = {'data': items}
            return fake

        pages = [
            response_for([
                {'id': '1', 'attributes': {'number': 1, 'canonicalTitle': 'Episode 1'}},
                {'id': '2', 'attributes': {'number': 2, 'canonicalTitle': 'Episode 2'}},
            ]),
            response_for([
                {'id': '3', 'attributes': {'number': 3, 'canonicalTitle': 'Episode 3'}},
            ]),
        ]
        with patch('anime_metadata.cache_manager.get', return_value=None), \
             patch('anime_metadata.cache_manager.set'), \
             patch('anime_metadata.requests.get', side_effect=pages) as request:
            episodes = KitsuClient().episodes(12, page_size=2)

        self.assertEqual([episode['number'] for episode in episodes], [1, 2, 3])
        self.assertEqual(request.call_count, 2)
        self.assertEqual(episodes[0]['language_availability']['arabic_sub'], 'unknown')
        self.assertIsNone(episodes[0]['playback_available'])

    def test_episode_completeness_requires_expected_finished_roster(self):
        client = AnimeMetadataClient()
        anime = {'episodes': 3, 'status': 'FINISHED'}
        kitsu_anime = {'kitsu_id': 12}
        with patch.object(client.anilist, 'get', return_value=anime), \
             patch.object(client.kitsu, 'find_by_anilist_id', return_value=kitsu_anime), \
             patch.object(client.kitsu, 'episodes', return_value=[
                 {'number': 1}, {'number': 2}, {'number': 3},
             ]):
            complete = client.episodes(21)
        self.assertEqual(complete['episode_roster_status'], 'verified_complete')
        self.assertEqual(complete['playback_coverage_status'], 'unknown')

        with patch.object(client.anilist, 'get', return_value=anime), \
             patch.object(client.kitsu, 'find_by_anilist_id', return_value=kitsu_anime), \
             patch.object(client.kitsu, 'episodes', return_value=[
                 {'number': 1}, {'number': 3},
             ]):
            incomplete = client.episodes(21)
        self.assertEqual(incomplete['episode_roster_status'], 'unverified')
        self.assertEqual(incomplete['missing_episode_numbers'], [2])


if __name__ == '__main__':
    unittest.main()
