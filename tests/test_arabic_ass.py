"""Arabic .ass files (the usual format for anime) are read, and one refused file isn't the end."""
import io
import unittest
import zipfile
from unittest.mock import Mock, patch

import requests

import arabic_subtitles as subs

HEADER = ('[Script Info]\r\nTitle: x\r\n\r\n[Events]\r\n'
          'Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\r\n')


def line(start, end, text):
    return f'Dialogue: 0,{start},{end},Default,,0,0,0,,{text}\r\n'


def ass(*extra):
    return HEADER + ''.join(line(f'0:00:{n:02d}.00', f'0:00:{n:02d}.90', f'سطر {n}') for n in range(10, 16)) + ''.join(extra)


def zipped(**files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for name, text in files.items():
            archive.writestr(name.replace('_', '.'), text)
    return data.getvalue()


class AssTests(unittest.TestCase):
    def test_dialogue_is_read_in_order_without_formatting(self):
        cues = subs.parse_ass_cues(ass(
            line('0:00:01.40', '0:00:03.65', '{\\i1\\b1}\u202bنعم، أهلاً\u202c\\Nيا صديقي'),
            line('0:00:01.40', '0:00:03.65', '{\\bord4}نعم، أهلاً\\Nيا صديقي')))
        self.assertEqual(cues[0], ('00:00:01.400', '00:00:03.650', 'نعم، أهلاً\nيا صديقي'))
        self.assertEqual(len(cues), 7)  # the second layer of the same line is dropped

    def test_signs_karaoke_and_drawings_are_left_out(self):
        text = '\n'.join(body for _, _, body in subs.parse_ass_cues(ass(
            line('0:00:20.00', '0:00:21.00', '{\\an8\\pos(320,50)}لافتة'),
            line('0:00:20.00', '0:00:21.00', '{\\k20}أغ{\\k30}نية'),
            line('0:00:20.00', '0:00:21.00', '{\\p1}m 0 0 l 100 0{\\p0}'))))
        for left_out in ('لافتة', 'نية', 'm 0 0'):
            self.assertNotIn(left_out, text)

    def test_zip_picks_the_episode_and_prefers_srt(self):
        two = zipped(**{'Show_S01E01_ass': ass(), 'Show_S01E02_ass': ass().replace('سطر', 'ثانية')})
        self.assertIn('ثانية 10', subs._subtitle_from_download(two, 2))
        srt = '\n\n'.join(f'{n}\n00:00:{n:02d},000 --> 00:00:{n:02d},900\nsrt {n}' for n in range(10, 16))
        self.assertIn('srt 10', subs._subtitle_from_download(zipped(a_ass=ass(), a_srt=srt), 1))


class RefusedFileTests(unittest.TestCase):
    def _search(self, *downloads):
        found = Mock(ok=True, status_code=200)
        found.json.return_value = {'status': True, 'subtitles': [
            {'season': 1, 'episode': 1, 'url': f'/subtitle/{n}.zip'} for n in range(len(downloads))]}
        with patch.object(subs.requests, 'get', side_effect=[found, *downloads]):
            return subs.from_subdl(subs.Episode('tv', 1, 1, 1))

    def _refused(self):
        response = Mock(ok=False, status_code=403)
        response.raise_for_status.side_effect = requests.HTTPError('403')
        return response

    def test_the_next_file_is_tried(self):
        self.assertIn('سطر 10', self._search(self._refused(), Mock(ok=True, status_code=200, content=ass().encode())))

    def test_only_refused_files_is_an_error_not_a_miss(self):
        with self.assertRaises(requests.HTTPError):
            self._search(self._refused())


if __name__ == '__main__':
    unittest.main()
