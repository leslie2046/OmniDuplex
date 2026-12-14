"""Integration tests use an isolated disposable PostgreSQL container only."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
import console_backup as backup


class BackupTest(unittest.TestCase):
    def test_archive_rejects_symlinks_and_invalid_files(self):
        with tempfile.TemporaryDirectory() as root:
            root=Path(root)
            path=root/"invalid.dump"
            path.write_bytes(b"bad archive")
            with self.assertRaises(ValueError):
                with backup.archive(path):
                    pass
            link=root/"link.dump"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                with backup.archive(link):
                    pass

    def test_archive_rewinds_underlying_descriptor(self):
        with tempfile.TemporaryDirectory() as root:
            path=Path(root)/"sample.dump"
            expected=b"PGDMP"+b"x"*100
            path.write_bytes(expected)
            with backup.archive(path) as source:
                for _ in range(3):
                    source.seek(0)
                    result=subprocess.run([sys.executable,"-c","import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"],
                                          stdin=source,capture_output=True,check=True)
                    self.assertEqual(result.stdout,expected)

    @unittest.skipUnless(os.getenv("OD_BACKUP_INTEGRATION")=="1","requires disposable Docker PostgreSQL")
    def test_roundtrip_and_rollback(self):
        name="od-backup-ci-"+uuid.uuid4().hex[:12]
        def docker(*args,**kw):
            return subprocess.run(["docker",*args],check=True,**kw)
        def compose(*args,**kw):
            if args==("stop","web","api"):
                return
            self.assertEqual(args[:3],("exec","-T","db"))
            return docker("exec","-i",name,*args[3:],**kw)
        def sql(statement):
            return docker("exec",name,"psql","-X","-U","console","-d","omniduplex",
                          "-At","-v","ON_ERROR_STOP=1","-c",statement,capture_output=True,text=True).stdout.strip()
        try:
            docker("run","-d","--name",name,"-e","POSTGRES_USER=console","-e","POSTGRES_DB=omniduplex",
                   "-e","POSTGRES_PASSWORD=ci-only","postgres:17-alpine",stdout=subprocess.DEVNULL)
            import time
            for _ in range(60):
                result=subprocess.run(["docker","exec",name,"pg_isready","-h","127.0.0.1","-U","console","-d","omniduplex"],
                                      stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                if result.returncode==0:
                    break
                time.sleep(1)
            else:
                self.fail("PostgreSQL did not start")
            sql("CREATE TABLE sample (id int PRIMARY KEY); INSERT INTO sample VALUES (42)")
            with tempfile.TemporaryDirectory() as folder:
                folder=Path(folder)
                original=backup.dump(compose,folder)
                self.assertEqual(original.stat().st_mode & 0o777,0o600)
                sql("UPDATE sample SET id=99; CREATE TABLE newer (id int)")
                with backup.archive(original) as source:
                    backup.restore(compose,folder,source)
                self.assertEqual(sql("SELECT id FROM sample"),"42")
                self.assertEqual(sql("SELECT to_regclass('public.newer') IS NULL"),"t")
                self.assertEqual(len(list(folder.glob("pre-restore-*.dump"))),1)
                # A deliberately injected failing SQL statement must roll
                # back the entire replacement including DROP SCHEMA.
                sql("UPDATE sample SET id=77")
                with backup.archive(original) as source:
                    broken=backup.RESTORE_SCRIPT.replace('psql -X', 'printf "\\nSELECT 1/0;\\n" >> "$work/restore.sql"\npsql -X')
                    with self.assertRaises(subprocess.CalledProcessError):
                        backup.db(compose,"sh","-eu","-c",broken,stdin=source)
                self.assertEqual(sql("SELECT id FROM sample"),"77")
        finally:
            subprocess.run(["docker","rm","-f","-v",name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)


if __name__=="__main__":
    unittest.main()
