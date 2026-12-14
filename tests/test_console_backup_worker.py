from datetime import datetime,timedelta,timezone
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import console_backup_worker as worker


class WorkerTests(unittest.TestCase):
    def test_retention_never_deletes_manual_or_safety_backups(self):
        now=datetime(2026,12,14,tzinfo=timezone.utc)
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder)
            def make(age,prefix="scheduled"):
                stamp=(now-timedelta(days=age)).strftime("%Y%m%dT%H%M%SZ")
                path=folder/(prefix+"-"+stamp+"-1234abcd.dump")
                path.write_bytes(b"PGDMP-test")
                path.chmod(0o600)
                return path
            recent=make(1)
            old1=make(8)
            old2=make(9)
            expired=make(10)
            manual=make(100,"console")
            safety=make(100,"pre-restore")
            invalid=folder/"scheduled-invalid.dump"
            invalid.touch()
            symlink=folder/"scheduled-20200101T000000Z-1234abcd.dump"
            symlink.symlink_to(manual)
            worker.prune(folder,now,7,3)
            for item in (recent,old1,old2,manual,safety,invalid):
                self.assertTrue(item.exists())
            self.assertTrue(symlink.is_symlink())
            self.assertFalse(expired.exists())

    def test_failed_backup_does_not_prune(self):
        with tempfile.TemporaryDirectory() as folder:
            with patch.object(worker,"dump",side_effect=OSError("failure")),patch.object(worker,"prune") as prune:
                with self.assertRaises(OSError):
                    worker.run_once(Path(folder),7,3)
                prune.assert_not_called()

    def test_configuration_bounds(self):
        for value in ("0","169","invalid"):
            with patch.dict(os.environ,{"BACKUP_INTERVAL_HOURS":value}):
                with self.assertRaises(ValueError):
                    worker.setting("BACKUP_INTERVAL_HOURS",24,1,168)


if __name__=="__main__":
    unittest.main()
