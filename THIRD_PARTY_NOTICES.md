# Third-party notices

DocKitchen is licensed under Apache-2.0 (see LICENSE and NOTICE). It runs with the packages below, each under its own license. This file is made by `scripts/build_third_party_notices.py` from `uv.lock`; do not edit it by hand.

## Runtime dependencies

| Package | Version | License | Project |
| --- | --- | --- | --- |
| annotated-doc | 0.0.7 | MIT | https://github.com/fastapi/annotated-doc |
| annotated-types | 0.8.0 | MIT | https://github.com/annotated-types/annotated-types |
| anyio | 4.16.0 | MIT | https://github.com/agronholm/anyio |
| attrs | 26.1.0 | MIT | https://github.com/python-attrs/attrs |
| authlib | 1.9.12 | BSD-3-Clause | https://github.com/authlib/authlib |
| bcrypt | 5.0.0 | Apache-2.0 | https://github.com/pyca/bcrypt/ |
| certifi | 2026.11.20 | MPL-2.0 | https://github.com/certifi/python-certifi |
| cffi | 2.1.1 | MIT-0 | https://github.com/python-cffi/cffi |
| click | 8.5.1 | BSD-3-Clause | https://github.com/pallets/click/ |
| cryptography | 51.0.1 | Apache-2.0 OR BSD-3-Clause | https://github.com/pyca/cryptography |
| fastapi | 0.163.2 | MIT | https://github.com/fastapi/fastapi |
| fasteners | 0.20 | Apache-2.0 | https://github.com/harlowja/fasteners |
| greenlet | 3.5.6 | MIT AND PSF-2.0 | https://greenlet.readthedocs.io |
| h11 | 0.16.0 | MIT | https://github.com/python-hyper/h11 |
| httpcore | 1.0.9 | BSD-3-Clause | https://www.encode.io/httpcore/ |
| httpx | 0.29.0 | BSD-3-Clause | https://github.com/encode/httpx |
| httpx-sse | 0.4.3 | MIT | https://github.com/florimondmanca/httpx-sse |
| idna | 3.22 | BSD-3-Clause | https://github.com/kjd/idna |
| joserfc | 1.8.0 | BSD-3-Clause | https://github.com/authlib/joserfc |
| jsonschema | 4.26.0 | MIT | https://github.com/python-jsonschema/jsonschema |
| jsonschema-specifications | 2025.9.1 | MIT | https://github.com/python-jsonschema/jsonschema-specifications |
| mcp | 1.30.0 | MIT | https://modelcontextprotocol.io |
| opentelemetry-api | 1.46.1 | Apache-2.0 | https://github.com/open-telemetry/opentelemetry-python/tree/main/opentelemetry-api |
| pillow | 13.0.0 | MIT-CMU | https://python-pillow.org |
| pixeltable-pgserver | 0.6.0 | Apache-2.0 | https://pixeltable.com/ |
| platformdirs | 4.16.0 | MIT | https://github.com/tox-dev/platformdirs |
| psutil | 7.2.2 | BSD-3-Clause | https://github.com/giampaolo/psutil |
| psycopg2-binary | 2.9.11 | LGPL with exceptions | https://psycopg.org/ |
| pycparser | 3.12 | BSD-3-Clause | https://github.com/eliben/pycparser |
| pydantic | 2.14.4 | MIT | https://github.com/pydantic/pydantic |
| pydantic-core | 2.50.5 | MIT | https://github.com/pydantic |
| pydantic-settings | 2.16.4 | MIT | https://github.com/pydantic/pydantic-settings |
| pyjwt | 2.15.1 | MIT | https://github.com/jpadilla/pyjwt |
| python-dotenv | 1.2.4 | BSD-3-Clause | https://github.com/theskumar/python-dotenv |
| python-multipart | 0.0.37 | Apache-2.0 | https://github.com/Kludex/python-multipart |
| pywin32 | 312 | PSF-2.0 | https://github.com/mhammond/pywin32 |
| pyyaml | 6.0.5 | MIT | https://github.com/yaml/pyyaml |
| referencing | 0.37.0 | MIT | https://github.com/python-jsonschema/referencing |
| rpds-py | 2026.9.1 | MIT | https://github.com/crate-py/rpds |
| sqlalchemy | 2.0.48 | MIT | https://www.sqlalchemy.org |
| sse-starlette | 3.7.1 | BSD-3-Clause | https://github.com/sysid/sse-starlette |
| starlette | 1.11.2 | BSD-3-Clause | https://github.com/Kludex/starlette |
| typing-extensions | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| typing-inspection | 0.4.5 | MIT | https://github.com/pydantic/typing-inspection |
| uvicorn | 0.41.0 | BSD-3-Clause | https://uvicorn.dev/ |

## With the `anthropic` extra

Installed only with `dockitchen[anthropic]` (or `[all]`).

| Package | Version | License | Project |
| --- | --- | --- | --- |
| anthropic | 2.20.0 | Apache-2.0 | https://github.com/anthropics/anthropic-sdk-python |
| docstring-parser | 0.18.0 | MIT | https://github.com/rr-/docstring_parser |
| httpcore2 | 2.18.4 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httpx2 | 2.18.4 | BSD-3-Clause AND MIT | https://github.com/pydantic/httpx2 |
| httpx2-jsfetch | 1.0 | BSD-3-Clause | https://pypi.org/project/httpx2-jsfetch/ |
| jiter | 0.19.0 | MIT | https://github.com/pydantic/jiter/ |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | https://github.com/python-trio/sniffio |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |

## With the `keyring` extra

Installed only with `dockitchen[keyring]` (or `[all]`).

| Package | Version | License | Project |
| --- | --- | --- | --- |
| backports-tarfile | 1.2.0 | MIT | https://github.com/jaraco/backports.tarfile |
| importlib-metadata | 8.9.0 | Apache-2.0 | https://github.com/python/importlib_metadata |
| jaraco-classes | 3.4.0 | MIT | https://github.com/jaraco/jaraco.classes |
| jaraco-context | 6.1.2 | MIT | https://github.com/jaraco/jaraco.context |
| jaraco-functools | 4.6.0 | MIT | https://github.com/jaraco/jaraco.functools |
| jeepney | 0.9.0 | MIT | https://gitlab.com/takluyver/jeepney |
| keyring | 25.7.0 | MIT | https://github.com/jaraco/keyring |
| more-itertools | 11.2.1 | MIT | https://github.com/more-itertools/more-itertools |
| pywin32-ctypes | 0.2.3 | BSD-3-Clause | https://github.com/enthought/pywin32-ctypes |
| secretstorage | 3.5.0 | BSD-3-Clause | https://github.com/mitya57/secretstorage |
| zipp | 4.1.2 | MIT | https://github.com/jaraco/zipp |

## With the `litellm` extra

Installed only with `dockitchen[litellm]` (or `[all]`).

| Package | Version | License | Project |
| --- | --- | --- | --- |
| aiohappyeyeballs | 2.7.1 | PSF-2.0 | https://github.com/aio-libs/aiohappyeyeballs |
| aiohttp | 3.14.5 | Apache-2.0 AND MIT | https://github.com/aio-libs/aiohttp |
| aiosignal | 1.4.0 | Apache 2.0 | https://github.com/aio-libs/aiosignal |
| boto3 | 1.44.23 | Apache-2.0 | https://github.com/boto/boto3 |
| botocore | 1.44.23 | Apache-2.0 | https://github.com/boto/botocore |
| cachetools | 7.3.6 | MIT | https://github.com/tkem/cachetools/ |
| charset-normalizer | 3.5.3 | MIT | https://github.com/jawah/charset_normalizer |
| colorama | 0.4.6 | BSD-3-Clause | https://github.com/tartley/colorama |
| fastuuid | 0.14.0 | BSD | https://github.com/thedrow/fastuuid/ |
| filelock | 4.5.1 | MIT | https://github.com/tox-dev/filelock |
| frozenlist | 1.8.0 | Apache-2.0 | https://github.com/aio-libs/frozenlist |
| fsspec | 2026.9.0 | BSD-3-Clause | https://github.com/fsspec/filesystem_spec |
| hf-xet | 1.8.2 | Apache-2.0 | https://github.com/huggingface/xet-core |
| httpcore2 | 2.18.4 | BSD-3-Clause | https://github.com/pydantic/httpx2 |
| httpx2 | 2.18.4 | BSD-3-Clause AND MIT | https://github.com/pydantic/httpx2 |
| httpx2-jsfetch | 1.0 | BSD-3-Clause | https://pypi.org/project/httpx2-jsfetch/ |
| huggingface-hub | 2.7.0 | Apache-2.0 | https://github.com/huggingface/huggingface_hub |
| importlib-metadata | 8.9.0 | Apache-2.0 | https://github.com/python/importlib_metadata |
| jinja2 | 3.1.6 | BSD | https://github.com/pallets/jinja/ |
| jiter | 0.19.0 | MIT | https://github.com/pydantic/jiter/ |
| jmespath | 1.1.0 | MIT | https://github.com/jmespath/jmespath.py |
| litellm | 1.116.0 | MIT | https://litellm.ai |
| markupsafe | 3.0.4 | BSD-3-Clause | https://github.com/pallets/markupsafe/ |
| multidict | 7.2.1 | Apache-2.0 | https://github.com/aio-libs/multidict |
| openai | 3.67.0 | Apache-2.0 | https://github.com/openai/openai-python |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause | https://github.com/pypa/packaging |
| propcache | 0.5.4 | Apache-2.0 | https://github.com/aio-libs/propcache |
| python-dateutil | 2.9.0.post0 | Dual License | https://github.com/dateutil/dateutil |
| regex | 2026.12.10 | Apache-2.0 AND CNRI-Python | https://github.com/mrabarnett/mrab-regex |
| requests | 2.34.2 | Apache-2.0 | https://github.com/psf/requests |
| s3transfer | 0.19.3 | Apache License 2.0 | https://github.com/boto/s3transfer |
| six | 1.17.0 | MIT | https://github.com/benjaminp/six |
| sniffio | 1.3.1 | MIT OR Apache-2.0 | https://github.com/python-trio/sniffio |
| tiktoken | 0.14.0 | MIT License | https://github.com/openai/tiktoken |
| tokenizers | 0.23.3 | Apache-2.0 | https://github.com/huggingface/tokenizers |
| tqdm | 4.70.1 | MPL-2.0 AND MIT | https://tqdm.github.io |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| urllib3 | 2.8.0 | MIT | https://github.com/urllib3/urllib3 |
| yarl | 1.25.1 | Apache-2.0 | https://github.com/aio-libs/yarl |
| zipp | 4.1.2 | MIT | https://github.com/jaraco/zipp |
## Copied into this package

- **Code ported from DataOps TestGen** (Apache-2.0, Copyright DataKitchen, Inc.,
  https://github.com/DataKitchen/dataops-testgen). Each ported file says so on its first line, naming the TestGen file
  it came from: `server/db.py`, `server/mcp_confirm.py`, `server/mcp_errors.py`, `server/mcp_http.py`,
  `server/middleware.py`, `server/oauth/metadata.py`, `server/oauth/models.py`, `server/oauth/routes.py`,
  `server/oauth/server.py`, `server/oauth/tokens.py`, `server/pg.py` and `server/workers.py`, all under
  `src/dockitchen/`.
- **Personal access tokens**, adapted from DataOps TestGen Enterprise (Copyright DataKitchen, Inc.):
  `src/dockitchen/server/pat.py`, `src/dockitchen/app/api/tokens.py` and the tokens page
  (`src/dockitchen/app/static/pages/tokens.js`, `tokens.css`).
- **PostgreSQL**, the embedded database. It is not copied into this package: the `pixeltable-pgserver` wheel listed
  above ships PostgreSQL's binaries (PostgreSQL License, Copyright The PostgreSQL Global Development Group and The
  Regents of the University of California, https://www.postgresql.org/about/licence/).
- **`src/dockitchen/server/data/common-passwords.txt`**, SecLists'
  `Passwords/Common-Credentials/10k-most-common.txt`, unmodified (MIT, Copyright (c) 2018 Daniel Miessler,
  https://github.com/danielmiessler/SecLists).
