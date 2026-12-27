#!/usr/bin/env python3
"""Temporary authenticated read-only model list to configure one test App."""
import argparse
import asyncio
import os
import secrets

from realtime_test_config import read_literal_file, ROOT, R01_FIXTURE_TOKEN, TestConfigError
from realtime_r01_provider_fixture import R01ProviderFixture, TOKEN_PATTERN, validate_host, MODEL


async def serve(values):
    host=values.get("OD_ACCEPTANCE_R01_FIXTURE_HOST","127.0.0.1")
    token=values.get(R01_FIXTURE_TOKEN,"")
    port=int(values.get("OD_ACCEPTANCE_R01_FIXTURE_PORT","18198"))
    if (values.get("OD_TEST_MODE") != "staging" or not validate_host(host)
            or TOKEN_PATTERN.fullmatch(token) is None
            or len(set(token.removeprefix("od_fixture_"))) < 8
            or not 1024 <= port <= 65535):
        raise ValueError("invalid catalog fixture config")
    async with R01ProviderFixture(token,marker=secrets.token_hex(16),port=port,host=host,
                                  ttl=120,catalog_only=True) as fixture:
        print("R01 read-only model catalog:",fixture.base_url, "Model:",MODEL,flush=True)
        print("Use Xinference preset; GET /v1/models only. Expires in 120s. Ctrl-C to stop.",flush=True)
        await asyncio.sleep(120)


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--confirm-staging",action="store_true")
    args=p.parse_args()
    if not args.confirm_staging:
        print("BLOCKED: explicit staging confirmation required")
        return 2
    try:
        file=read_literal_file(ROOT/".env.test")
        keys=("OD_TEST_MODE",R01_FIXTURE_TOKEN,"OD_ACCEPTANCE_R01_FIXTURE_HOST","OD_ACCEPTANCE_R01_FIXTURE_PORT")
        values={key:os.environ.get(key,file.get(key,"")) for key in keys if key in file or key in os.environ}
        asyncio.run(serve(values))
    except KeyboardInterrupt:
        print("R01 read-only model catalog stopped.")
    except (OSError,ValueError,TestConfigError):
        print("BLOCKED: invalid configuration or private catalog endpoint unavailable")
        return 2
    return 0


if __name__=="__main__":
    raise SystemExit(main())
