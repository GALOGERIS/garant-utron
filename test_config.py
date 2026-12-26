import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bot.config import Config


class ConfigTests(unittest.TestCase):
    def test_public_guarantor_name_is_always_utronix(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            env_file = Path(temp_dir) / '.env'
            env_file.write_text(
                'BOT_TOKEN=test-token\n'
                'DEAL_CHAT_ID=-100123\n'
                'GUARANTOR_USER_ID=1634037980\n'
                'GUARANTOR_USERNAME=utronixmquswweosx\n'
                'OWNER_USER_ID=999\n',
                encoding='utf-8',
            )
            with patch.dict(os.environ, {'BOT_ENV_FILE': str(env_file)}, clear=True):
                config = Config.load(Path(temp_dir))
            self.assertEqual(config.guarantor_username, 'utronix')


if __name__ == '__main__':
    unittest.main()
