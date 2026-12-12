"""Phase 4: streaming providers, the playback check and admin management.

In-memory SQLite only. Stream URLs here are test values on reserved .test hosts:
none of them is a real broadcast.
"""
import unittest
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

from flask import g
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from config import api_config
from database import Base, FootballStream
from football_streaming import (
    NO_STREAM_MESSAGE,
    OfficialYouTubeProvider,
    StreamAdmin,
    StreamValidationError,
    StreamingRegistry,
    authorize,
    viewer_country,
)

MATCH = 'football-data:501'
SOON = (datetime.utcnow() + timedelta(hours=3)).replace(microsecond=0).isoformat() + 'Z'
NOTE = 'Rights-holder test contract, 2026-12-12'


import football_providers  # noqa: E402

# Tests never read or write the saved provider answers in homeflix.db
football_providers.snapshot_store = None

class StreamingTestCase(unittest.TestCase):
    def setUp(self):
        engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
        Base.metadata.create_all(engine)
        self.registry = StreamingRegistry(sessionmaker(bind=engine))
        self.admin = StreamAdmin(self.registry)

    def add_feed_provider(self, **extra):
        return self.admin.create_provider({'id': 'club-tv', 'name': 'Club TV', 'enabled': True,
                                           'allowedHosts': ['cdn.club.test'], **extra})

    def hls(self, **extra):
        data = {'matchId': MATCH, 'providerId': 'club-tv', 'playbackType': 'authorized_hls',
                'playbackUrl': 'https://cdn.club.test/live/master.m3u8', 'expiresAt': SOON,
                'authorizationNote': NOTE, 'authorizationStatus': 'verified'}
        data.update(extra)
        return self.admin.create_stream(data, user_id=1)


class NoStreamTests(StreamingTestCase):
    def test_no_stream_means_the_exact_message_and_no_options(self):
        playback = self.registry.availability({'id': MATCH}, 'MA')
        self.assertFalse(playback['available'])
        self.assertEqual(playback['message'], NO_STREAM_MESSAGE)
        self.assertEqual((playback['options'], playback['url'], playback['type']), ([], None, None))

    def test_official_links_are_the_enabled_built_in_providers(self):
        links = self.registry.availability({'id': MATCH}, None)['officialViewingLinks']
        self.assertEqual({link['provider'] for link in links}, {'fifa-plus', 'uefa-tv', 'snrt-live'})
        self.assertIn('https://www.fifa.com/en/dazn', {link['url'] for link in links})

        self.admin.update_provider('snrt-live', {'enabled': False})
        links = self.registry.availability({'id': MATCH}, None)['officialViewingLinks']
        self.assertNotIn('snrt-live', {link['provider'] for link in links})

    def test_every_provider_follows_the_contract(self):
        for provider in self.registry.providers():
            info = provider.get_provider_information()
            self.assertFalse(info['publicStreamingApi'])
            self.assertEqual(provider.get_available_events(), [])
            self.assertEqual(provider.get_playback_options(MATCH), [])
            self.assertFalse(provider.check_availability(MATCH)['available'])
            self.assertEqual(provider.get_event_details(MATCH)['streams'], [])


class AuthorizationGateTests(StreamingTestCase):
    def setUp(self):
        super().setUp()
        self.add_feed_provider()

    def test_a_verified_feed_is_offered_with_every_field(self):
        self.hls(language='ar')
        playback = self.registry.availability({'id': MATCH}, 'MA')
        self.assertTrue(playback['available'])
        option = playback['options'][0]
        self.assertEqual({key: option[key] for key in ('providerId', 'providerName', 'eventId', 'playbackType',
                                                       'playbackUrl', 'availabilityCountries', 'language',
                                                       'authorizationStatus')},
                         {'providerId': 'club-tv', 'providerName': 'Club TV', 'eventId': MATCH,
                          'playbackType': 'authorized_hls', 'playbackUrl': 'https://cdn.club.test/live/master.m3u8',
                          'availabilityCountries': [], 'language': 'ar', 'authorizationStatus': 'verified'})
        self.assertTrue(option['expiresAt'].endswith('Z'))

    def test_pending_and_rejected_streams_are_not_offered(self):
        self.hls(authorizationStatus='pending')
        self.hls(authorizationStatus='rejected')
        self.assertFalse(self.registry.availability({'id': MATCH}, 'MA')['available'])

    def test_an_expired_stream_is_not_offered(self):
        self.hls()
        later = datetime.utcnow() + timedelta(hours=4)
        self.assertFalse(self.registry.availability({'id': MATCH}, 'MA', now=later)['available'])
        self.assertEqual(self.admin.list_streams()[0]['effectiveStatus'], 'verified')

    def test_countries_limit_who_sees_a_stream(self):
        self.hls(availabilityCountries='ma, fr')
        self.assertTrue(self.registry.availability({'id': MATCH}, 'MA')['available'])
        self.assertFalse(self.registry.availability({'id': MATCH}, 'US')['available'])
        self.assertFalse(self.registry.availability({'id': MATCH}, None)['available'])  # country unknown

    def test_a_turned_off_provider_hides_its_streams(self):
        self.hls()
        self.admin.update_provider('club-tv', {'enabled': False})
        self.assertFalse(self.registry.availability({'id': MATCH}, 'MA')['available'])

    def test_a_feed_needs_an_expiry_and_a_written_authorization_to_be_verified(self):
        with self.assertRaisesRegex(StreamValidationError, 'expiresAt'):
            self.hls(expiresAt=None)
        with self.assertRaisesRegex(StreamValidationError, 'who authorized'):
            self.hls(authorizationNote='')
        with self.assertRaisesRegex(StreamValidationError, 'past'):
            self.hls(expiresAt='2026-01-01T00:00:00Z')

    def test_urls_must_be_https_on_the_providers_hosts_and_the_right_format(self):
        for url in ('http://cdn.club.test/live/master.m3u8', 'https://elsewhere.test/live/master.m3u8',
                    'https://cdn.club.test/live/video.mp4', 'https://user:pw@cdn.club.test/live/master.m3u8'):
            with self.assertRaises(StreamValidationError, msg=url):
                self.hls(playbackUrl=url)
        with self.assertRaisesRegex(StreamValidationError, 'mpd'):
            self.hls(playbackType='authorized_dash')

    def test_a_row_changed_outside_the_admin_routes_is_still_checked(self):
        self.hls()
        session = self.registry.session_factory()
        session.query(FootballStream).update({'playback_url': 'https://evil.test/master.m3u8'})
        session.commit()
        session.close()
        self.assertFalse(self.registry.availability({'id': MATCH}, 'MA')['available'])
        self.assertIn('https on', self.admin.list_streams()[0]['reason'])

    def test_official_link_providers_allow_links_only(self):
        with self.assertRaisesRegex(StreamValidationError, 'does not allow'):
            self.admin.create_stream({'matchId': MATCH, 'providerId': 'uefa-tv', 'playbackType': 'authorized_hls',
                                      'playbackUrl': 'https://www.uefa.tv/live.m3u8'}, 1)
        link = self.admin.create_stream({'matchId': MATCH, 'providerId': 'uefa-tv',
                                         'playbackType': 'official_external',
                                         'playbackUrl': 'https://www.uefa.tv/video/example',
                                         'authorizationStatus': 'verified', 'authorizationNote': NOTE}, 1)
        self.assertTrue(link['shownToViewers'])
        playback = self.registry.availability({'id': MATCH}, None)
        self.assertEqual(playback['type'], 'official_external')
        self.assertFalse(playback['embedAllowed'])

    def test_in_page_playback_comes_before_official_pages(self):
        self.admin.create_stream({'matchId': MATCH, 'providerId': 'uefa-tv', 'playbackType': 'official_external',
                                  'playbackUrl': 'https://www.uefa.tv/video/example',
                                  'authorizationStatus': 'verified', 'authorizationNote': NOTE}, 1)
        self.hls()
        self.assertEqual([o['playbackType'] for o in self.registry.availability({'id': MATCH}, 'MA')['options']],
                         ['authorized_hls', 'official_external'])

    def test_built_in_providers_keep_their_hosts(self):
        with self.assertRaisesRegex(StreamValidationError, 'built-in'):
            self.admin.update_provider('uefa-tv', {'allowedHosts': ['evil.test']})
        with self.assertRaisesRegex(StreamValidationError, 'built-in'):
            self.admin.create_provider({'id': 'fifa-plus', 'name': 'Fake'})


class YouTubeTests(StreamingTestCase):
    def stream(self, url='https://www.youtube.com/watch?v=dQw4w9WgXcQ', **extra):
        data = {'matchId': MATCH, 'providerId': 'youtube-official', 'playbackType': 'official_embed',
                'playbackUrl': url, 'authorizationStatus': 'verified', 'authorizationNote': NOTE}
        data.update(extra)
        return self.admin.create_stream(data, 1)

    def test_links_become_privacy_enhanced_embeds(self):
        for url in ('https://youtu.be/dQw4w9WgXcQ', 'https://www.youtube.com/live/dQw4w9WgXcQ',
                    'https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=10'):
            self.assertEqual(OfficialYouTubeProvider().normalize_url(url, 'official_embed'),
                             'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ')
        with self.assertRaises(StreamValidationError):
            OfficialYouTubeProvider().normalize_url('https://www.youtube.com/@SomeChannel', 'official_embed')

    def test_with_an_api_key_only_embeddable_videos_from_approved_channels_are_verified(self):
        def answer(channel, embeddable=True):
            response = Mock()
            response.raise_for_status.return_value = None
            response.json.return_value = {'items': [{'snippet': {'channelId': channel},
                                                     'status': {'embeddable': embeddable, 'privacyStatus': 'public'}}]}
            return response
        with patch.object(api_config, 'YOUTUBE_API_KEY', 'test-key'), \
                patch.object(api_config, 'FOOTBALL_YOUTUBE_CHANNEL_IDS', 'UCofficial'):
            with patch('football_streaming.requests.get', return_value=answer('UCsomeoneelse')):
                with self.assertRaisesRegex(StreamValidationError, 'approved official channel'):
                    self.stream()
            with patch('football_streaming.requests.get', return_value=answer('UCofficial', embeddable=False)):
                with self.assertRaisesRegex(StreamValidationError, 'embedded'):
                    self.stream()
            with patch('football_streaming.requests.get', return_value=answer('UCofficial')):
                self.assertTrue(self.stream()['shownToViewers'])


class ViewerCountryTests(unittest.TestCase):
    def test_country_comes_only_from_cloudflare(self):
        self.assertEqual(viewer_country({'Cf-Connecting-IP': '1.2.3.4', 'CF-IPCountry': 'ma'}), 'MA')
        self.assertIsNone(viewer_country({'CF-IPCountry': 'MA'}))  # not through Cloudflare
        self.assertIsNone(viewer_country({'Cf-Connecting-IP': '1.2.3.4', 'CF-IPCountry': 'XX'}))


class AdminRouteTests(StreamingTestCase):
    def setUp(self):
        super().setUp()
        import media_server
        self.app = media_server.app
        self.saved_hooks = self.app.before_request_funcs.get(None, [])
        self.is_admin = False

        def fake_login():  # stands in for require_login, which reads homeflix.db
            g.user_id, g.username, g.is_admin = 1, 'tester', self.is_admin
        self.app.before_request_funcs[None] = [fake_login]
        self.addCleanup(self.app.before_request_funcs.__setitem__, None, self.saved_hooks)
        admin = patch.object(media_server, 'stream_admin', self.admin)
        admin.start()
        self.addCleanup(admin.stop)
        self.client = self.app.test_client()

    def test_non_admins_are_refused(self):
        self.assertEqual(self.client.get('/api/admin/football/providers').status_code, 403)
        self.assertEqual(self.client.post('/api/admin/football/streams', json={}).status_code, 403)

    def test_admin_adds_and_removes_a_stream(self):
        self.is_admin = True
        created = self.client.post('/api/admin/football/streams', json={
            'matchId': MATCH, 'providerId': 'uefa-tv', 'playbackType': 'official_external',
            'playbackUrl': 'https://www.uefa.tv/video/example'})
        self.assertEqual(created.status_code, 201)
        self.assertEqual(created.get_json()['authorizationStatus'], 'pending')
        bad = self.client.post('/api/admin/football/streams', json={'matchId': 'nope'})
        self.assertEqual(bad.status_code, 400)
        stream_id = created.get_json()['id']
        self.assertEqual(self.client.delete(f'/api/admin/football/streams/{stream_id}').status_code, 204)
        self.assertEqual(self.client.delete(f'/api/admin/football/streams/{stream_id}').status_code, 404)

    def test_writes_must_be_json(self):
        self.is_admin = True
        response = self.client.post('/api/admin/football/streams', data={'matchId': MATCH})
        self.assertEqual(response.status_code, 415)


if __name__ == '__main__':
    unittest.main()
