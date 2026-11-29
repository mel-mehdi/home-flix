import unittest
from unittest.mock import patch

from anime_metadata import (
    AniListClient,
    AnimeMetadataClient,
    KitsuClient,
    _normalize_anilist_media,
)


class AnimeMetadataTests(unittest.TestCase):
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


if __name__ == '__main__':
    unittest.main()
