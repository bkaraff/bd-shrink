import unittest

from bd_shrink.encode import audio_ext, sub_ext, sub_format


class EncodeHelperTests(unittest.TestCase):
    def test_audio_ext(self):
        self.assertEqual(audio_ext('ac3'), '.ac3')
        self.assertEqual(audio_ext('eac3'), '.eac3')
        self.assertEqual(audio_ext('dts'), '.dts')
        self.assertEqual(audio_ext('truehd'), '.thd')
        self.assertEqual(audio_ext('pcm_bluray'), '.wav')
        self.assertEqual(audio_ext('unknown'), '.ac3')

    def test_sub_ext_and_format(self):
        for codec in ('subrip', 'srt', 'text'):
            self.assertEqual(sub_ext(codec), 'srt')
            self.assertIsNone(sub_format(codec))
        self.assertEqual(sub_ext('hdmv_pgs'), 'sup')
        self.assertEqual(sub_format('hdmv_pgs'), 'sup')


if __name__ == '__main__':
    unittest.main()
