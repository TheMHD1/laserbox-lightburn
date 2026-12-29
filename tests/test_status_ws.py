import unittest
from laserbox.status_ws import lightburn_state, parse_status_frame

class StatusWebSocketTests(unittest.TestCase):
    def test_heartbeat(self):
        data = bytearray(10)
        data[6] = 10
        data[8] = 20
        frame = parse_status_frame(bytes(data))
        self.assertTrue(frame.heartbeat)
        self.assertTrue(frame.known)
        self.assertIsNone(frame.state)

    def test_state_payload(self):
        data = bytearray(10)
        data[6] = 1
        data[8] = 2
        frame = parse_status_frame(bytes(data) + b'P_WORKING')
        self.assertEqual(frame.state, 'P_WORKING')
        self.assertEqual(frame.text, 'P_WORKING')

    def test_unknown_is_not_safe(self):
        frame = parse_status_frame(bytes(10) + b'future-event')
        self.assertFalse(frame.known)
        self.assertIsNone(frame.state)
        self.assertEqual(lightburn_state(frame), 'Alarm')

    def test_embedded_state_word_is_not_accepted(self):
        frame = parse_status_frame(bytes(10) + b'NOT_P_WORKING')
        self.assertIsNone(frame.state)
        self.assertEqual(lightburn_state(frame), 'Alarm')

    def test_short_frame_rejected(self):
        with self.assertRaises(ValueError):
            parse_status_frame(b'123')

if __name__ == '__main__':
    unittest.main()
