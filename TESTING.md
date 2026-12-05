# Testing

## Windows physical-disk release checks

AmiFUSE pins upstream amitools 0.10.1, which includes the
physical-disk support, partition range locks, scheduler changes, and
`DosPktHandler.do_packet64()` AmiFUSE needs. AmiFUSE runs on vamos
internals that any amitools release may change, so the pin is exact, and
it moves only after CI has passed against the new release. CI's daily
scheduled run tests the newest amitools release and opens an issue,
"amitools X is out", that says whether the test jobs pass against it.
To try another amitools by hand, start the CI workflow with its
`amitools_spec` input, such as `amitools[vamos]` for the newest release or
a git requirement for an unreleased commit. Move the pin in
`pyproject.toml` and `AMITOOLS_SPEC` in `.github/workflows/ci.yml`
together.

The installed-wheel CI job checks ordinary-image commands with the
pinned `amitools[vamos]==0.10.1`, and with `machine68k==0.5.2`, the lowest
release the declared `machine68k>=0.5.2` allows. It
installs the AmiFUSE wheel with dependency resolution enabled, checks the
resulting dependencies, and exercises the installed package outside the
checkout.

Windows CI exercises named locks and unmount events across real processes
without opening a physical disk. The mount persistence test requires a
successful CLI unmount and process exit before reopening the image; it
does not force-kill the writer to make the test proceed. The sector and
volume-control tests use simulated Win32 devices. A real Windows CF/SD
reader still needs a write/unmount/reopen test before claiming hardware
validation.

### Global Windows drive letters

Elevated drive-letter mounts use WinFsp's mount-manager form. The Windows
mount tests cover both automatic selection from `R:` and explicit
`\\.\R:` syntax, check the volume's mount-manager GUID, write through the
drive, unmount using the opposite alias, check drive removal, and remount
to verify persistence. These tests require Administrator privileges.

An interactive Windows desktop test is also needed to verify the UAC
boundary; a service-context CI runner does not reproduce a split-token
Explorer session:

1. From Administrator PowerShell, mount a disposable copy of an image with
   `amifuse mount .\test.hdf --partition DH0 --mountpoint R: --write`.
2. From normal Explorer and a non-Administrator PowerShell window, confirm
   that `R:\` is visible, create a test file, and read its contents back.
3. From the Administrator shell, run `amifuse unmount R:`. Confirm the drive
   disappears from both shells and Explorer.
4. Remount the image read-only and confirm the test file and contents remain.
5. Repeat using `--mountpoint '\\.\R:'` and unmount with `R:`. An occupied
   letter must be rejected without replacing its existing drive.

Use the Administrator CLI to unmount elevated mounts; the normal desktop
tray cannot manage them. Do not broaden shutdown-event permissions to test
visibility.

This repo currently has two testing layers:

- top-level AmiFuse integration and smoke tests
- `amitools` unit / `pytask` / Amiga-side regression tests in an amitools
  checkout

`PERFORMANCE.md` records timing policy and current benchmark tables.
It is not the main "how do I run the tests?" document. This file is.

New to the project? See [CONTRIBUTING.md](CONTRIBUTING.md) for clone,
setup, and fixture resolution instructions.

## Fixtures

Top-level AmiFuse tests use images and drivers from:

`~/AmigaOS/AmiFuse/`

That directory is outside the repo on purpose. The fixture tree is now
split into:

- `~/AmigaOS/AmiFuse/drivers/`
- `~/AmigaOS/AmiFuse/fixtures/readonly/`
- `~/AmigaOS/AmiFuse/fixtures/downloaded/`
- `~/AmigaOS/AmiFuse/generated/`
- `~/AmigaOS/AmiFuse/bench/`
- `~/AmigaOS/AmiFuse/tmp/`
- `~/AmigaOS/AmiFuse/src/`

New scratch and generated images should live under:

`~/AmigaOS/AmiFuse/generated/`

Current canonical fixture set used by the matrix:

- `fixtures/readonly/pfs.hdf` with `drivers/pfs3aio`
- `fixtures/readonly/sfs.hdf` with `drivers/SmartFilesystem`
- `generated/bundled_ffs_seed.hdf` with the bundled FastFileSystem
- generated OFS floppy images with the bundled FastFileSystem
- `fixtures/downloaded/netbsdamiga92.hdf` with `drivers/BFFSFilesystem`
- `fixtures/readonly/AmigaOS3.2CD.iso` with `drivers/CDFileSystem`

The PFS3 mount/hash test lists the root directory of the PFS3 image and
picks a regular, read-enabled, non-`.info` file. It requires no particular
filename; if none exists, that comparison skips with a fixture-specific
reason. Discovery and reference hashing both finish before the test
mounts the image, so the test does not depend on concurrent access.

The `BFFS` NetBSD fixture is fetched on demand from the compressed
aminet payload if
`fixtures/downloaded/netbsdamiga92.hdf` is missing.

The FFS and OFS smoke images are generated locally under `generated/`;
no external image or FastFileSystem download is needed. The image-format
smoke test also generates an Emu68 MBR+RDB image with the bundled handler
embedded in its RDB, then mounts it without `--driver` to exercise
filesystem extraction from the partitioned image.

Additional explicit smoke coverage:

- `fixtures/readonly/AmigaOS3.2CD.iso` with
  `~/git/xcdfs/build/amiga/ODFileSystem`
- `drivers/pfs3aio-largefile`, pfs3aio built with `LARGE_FILE_SIZE=1`, turns
  on `tests/integration/test_large_files.py`, files above 4 GiB through the
  64 bit packets. Without it the test skips.

## Quick Start

Fastest high-signal top-level checks:

```sh
python3 tools/amifuse_matrix.py
python3 tools/readme_smoke.py
python3 tools/image_format_smoke.py
```

If these pass, the current read-only matrix, documented CLI examples,
and image-format smoke coverage are working.

## Top-Level AmiFuse Tests

### 1. Read-only Matrix

Run:

```sh
python3 tools/amifuse_matrix.py
```

What it covers:

- image inspect
- handler startup
- root listing
- one known-path lookup
- one small-file read
- one larger-file read
- flush / shutdown path

Default fixtures:

- `pfs3`
- `sfs`
- `ffs`
- `ofs`
- `bffs`
- `cdfs`

Dedicated explicit fixture:

- `odfs`

Output modes:

- default: markdown table
- `--json`: machine-readable result objects

Useful options:

```sh
python3 tools/amifuse_matrix.py --fixtures pfs3 sfs
python3 tools/amifuse_matrix.py --fixtures odfs
python3 tools/amifuse_matrix.py --runs 1
python3 tools/amifuse_matrix.py --timeout 120
python3 tools/amifuse_matrix.py --json
```

How to read failures:

- `inspect` failure usually means image detection or partition parsing
- `init` failure usually means handler startup or bootstrap broke
- `root` / `stat` / `small` / `large` failures usually mean filesystem
  packet handling or read-path regressions
- timeout means the worker never reached completion and usually points
  to a stuck handler loop or missing reply

### 2. Writable Smoke Matrix

Run:

```sh
python3 tools/amifuse_matrix.py \
  --fixtures ofs-rw ffs-rw pfs3-rw sfs-rw \
  --runs 3
```

What it adds beyond read-only smoke:

- `mkdir`
- file create
- write
- rename
- remount
- post-remount verify
- delete

These tests use scratch copies under:

`~/AmigaOS/AmiFuse/generated/`

They should not mutate the canonical seed fixtures.

### 3. Format Smoke Matrix

Run:

```sh
python3 tools/amifuse_matrix.py \
  --fixtures ofs-fmt ffs-fmt pfs3-fmt sfs-fmt \
  --runs 3
```

What it covers:

- create a fresh image
- create an RDB
- add the target partition
- format the filesystem through AmiFuse
- mount it read-write
- run writable smoke
- remount and verify

These are the best regression tests for post-format behavior.

### 4. Large Image Smoke

Run:

```sh
python3 tools/amifuse_matrix.py --fixtures pfs3-4g --runs 1 --json
python3 tools/amifuse_matrix.py --fixtures pfs3-part-4g --runs 1 --json
```

What it covers:

- sparse image larger than `4GiB`
- partition starting beyond the `4GiB` boundary
- partition whose filesystem itself spans more than `4GiB`
- format, write, remount, read-back, cleanup

This is not part of the default matrix because it is slower and creates
an ephemeral multi-gigabyte image.

Current limitation:

- the large-partition case verifies format and normal file I/O on a
  `>4GiB` partition
- it does not yet verify file offsets beyond `4GiB` through DOS handle
  APIs, because the current seek/setsize packet path is still `32-bit`

## README / Web Example Smoke

Run:

```sh
python3 tools/readme_smoke.py
```

or:

```sh
make example-smoke
```

What it covers:

- `amifuse inspect`
- `amifuse inspect --full`
- `rdb-inspect`
- `rdb-inspect --full`
- `rdb-inspect --json`
- `rdb-inspect --extract-fs`
- `driver-info`
- documented mount examples through a fake FUSE shim

This does not require a live FUSE mount. It is intended to catch
documentation drift and bootstrap-path regressions.

The README runner now uses the reorganized fixture layout under
`drivers/`, `fixtures/readonly/`, and `generated/`.

## Image Format Smoke

Run:

```sh
python3 tools/image_format_smoke.py
```

or:

```sh
make image-format-smoke
```

What it covers:

- direct `RDB/HDF`
- `ADF`
- `ISO 9660`
- Emu68-style `MBR+RDB`
- Parceiro-style `MBR+RDB`

The runner verifies both:

- image detection / inspect path
- mount bootstrap path through `mount_fuse()`

It uses a fake FUSE shim, so it exercises the real AmiFuse startup path
without requiring a live OS mount.

## Performance

Use:

```sh
python3 tools/amifuse_matrix.py
python3 tools/amifuse_matrix.py \
  --fixtures ofs-rw ffs-rw pfs3-rw sfs-rw \
  --runs 3
python3 tools/amifuse_matrix.py \
  --fixtures ofs-fmt ffs-fmt pfs3-fmt sfs-fmt \
  --runs 3
```

Then compare the results with:

[PERFORMANCE.md](PERFORMANCE.md)

Important interpretation rules:

- only compare like-for-like fixture recipes
- prefer `min / median / max` over single samples
- very small timings are noisy; do not overreact to one bad run
- the historical `PFS` baseline for this rebased line is `0.6s`

There is also an older focused benchmark:

```sh
make bench-pfs
```

That compares this checkout to another checkout and is still useful, but
the matrix is the main current performance harness.

## Amitools Tests

amitools has its own test tree and README, in a checkout of
[cnvogelg/amitools](https://github.com/cnvogelg/amitools):
[test/README.md](https://github.com/cnvogelg/amitools/blob/main/test/README.md)

The important buckets there are:

- `test/unit`
- `test/pytask`
- `test/suite`

Typical runs from the amitools checkout's root:

```sh
cd amitools
python3 -m pytest -q test/unit
python3 -m pytest -q test/pytask
python3 -m pytest -q --auto-build --flavor gcc test/suite
```

Notes:

- `pytest` is required
- some suite tests build Amiga binaries first
- compiler-dependent failures may be toolchain issues, not runtime
  regressions in AmiFuse itself

For the rebased `amifuse-0.5` work, many compatibility fixes landed with
new `amitools` tests already. Top-level AmiFuse matrix failures should be
triaged separately from amitools unit/suite failures.

## Failure Triage

Start with this order:

1. `python3 tools/amifuse_matrix.py --runs 1 --json`
2. rerun only the failing fixture with `--fixtures ...`
3. if it is a writable or format failure, rerun the matching `-rw` or
   `-fmt` fixture only
4. if a documented command fails, run `python3 tools/readme_smoke.py`
5. if the failure looks below the AmiFuse boundary, move into
   `amitools` tests next

In practice:

- `read-only matrix` catches mount/read regressions
- `writable matrix` catches packet/write/remount regressions
- `format matrix` catches format and post-format regressions
- `readme smoke` catches CLI and docs drift
- `amitools` tests catch lower-level runtime semantics

## Pytest Test Suite

The repo has a structured pytest test suite alongside the legacy tools/
scripts. Tests are organized into two layers:

| Layer | Location | Marker | Requires |
|-------|----------|--------|----------|
| Unit | `tests/unit/` | _(none)_ | Python + amifuse installed |
| Integration | `tests/integration/` | `integration` | machine68k; external fixtures unless marked `no_fixtures` |
| Mount | `tests/integration/` | `fuse` | FUSE backend (WinFSP/FUSE-T/fuse3); external fixtures unless marked `no_fixtures` |

### Bundled FastFileSystem

- `tests/unit/test_driver_resolver.py` checks the bundled handler against its
  provenance file and licence, the driver order (`--driver`, RDB, your drivers
  folder, bundled) and how the banner, `doctor` and `inspect`
  report it, and that the DOS ranges written in the help text and the README
  match the provenance file.
- `tools/readme_smoke.py` runs the README's `amifuse mount workbench.adf`
  example with an empty drivers folder, so the bundled handler serves it.
- `tests/integration/test_bundled_ffs.py` runs the bundled handler with no
  `--driver` on images it builds with amitools' `xdftool` and `rdbtool`: DOS0-7
  floppies (on DOS6/DOS7 also a long name, renamed and deleted), a DOS3 HD
  floppy, an RDB partition without a driver and a sparse
  image whose partition ends past 4 GiB. It needs machine68k but no external
  fixtures, so it is not `integration`-marked. Its `fuse`-marked mount tests
  run in the mount job, including the Windows launcher's command line.
- The `package-smoke` CI job checks that the installed wheel carries the
  handler, its licence and a matching sha256, and that `inspect` reports it.

### Quick Start

```sh
# Unit tests (all platforms, no external dependencies)
pytest tests/unit/ -v --timeout=30

# Integration tests using generated images (needs machine68k, no fixture repo)
pytest tests/integration/ -m no_fixtures -v --timeout=60

# Full integration suite (needs fixtures + machine68k)
pytest tests/integration/ -v --timeout=60

# Mount tests only (needs FUSE backend + fixtures)
pytest tests/integration/ -m fuse -v --timeout=60

# All tests
pytest tests/ -v --timeout=60
```

### Fixture Resolution

Integration tests marked `no_fixtures` use the bundled handler and generated
disk images. The other integration tests resolve external handler binaries
and disk images through a cascade:

1. `AMIFUSE_FIXTURE_ROOT` env var — point this at any directory containing
   `drivers/` (handler binaries) and `fixtures/readonly/` (disk images)
2. `../AmiFUSE-testing` sibling directory (relative to repo root)
3. `~/AmigaOS/AmiFuse` (default local path)
4. `None` → tests needing external fixtures skip with a clear message;
   tests marked `no_fixtures` still run

The fixture directory must contain at minimum:

```
<fixture-root>/
├── drivers/
│   ├── pfs3aio              # PFS3 handler binary
│   └── FastFileSystem        # FFS/OFS handler binary
└── fixtures/
    └── readonly/
        ├── pfs.hdf           # PFS3 hard drive image
        └── ofs.adf           # OFS floppy image
```

Set the env var to point at your fixture directory:

```sh
export AMIFUSE_FIXTURE_ROOT=/path/to/your/fixtures
pytest tests/integration/ -v
```

### Markers

| Marker | Meaning |
|--------|---------|
| `slow` | Slow tests (deselect with `-m "not slow"`) |
| `fuse` | Requires FUSE/WinFSP kernel driver |
| `integration` | Requires external fixtures and machine68k |
| `no_fixtures` | An `integration` test on the bundled FastFileSystem and an image from `tests/fixtures/images.py`: needs machine68k but no external fixtures |
| `windows` / `macos` / `linux` | Platform-specific tests |

### CI (GitHub Actions)

The CI workflow (`.github/workflows/ci.yml`) runs five jobs:

| Job | Platforms | Python | What |
|-----|-----------|--------|------|
| `package-smoke` | Linux, macOS, Windows | 3.11–3.15 | Builds the sdist and the wheel, installs the wheel with the amitools release it declares and checks it from outside the checkout |
| `unit-tests` | Linux, macOS, Windows | 3.11–3.15 | `pytest tests/unit/` |
| `integration-tests` | Linux, macOS, Windows | 3.13 | `pytest tests/integration/` with external fixtures |
| `tools-smoke` | Linux, macOS, Windows | 3.13 | `amifuse_matrix.py` + `image_format_smoke.py` |
| `mount-tests` | Linux, macOS, Windows | 3.13 | `pytest tests/integration/ -m fuse` with FUSE backend |

The `mount-tests` job installs a platform-specific FUSE backend:

- **Linux:** fuse3 + libfuse-dev (fuse2 ABI for fusepy)
- **macOS:** FUSE-T (user-space, no kext required) with libfuse compatibility symlink
- **Windows:** WinFSP via chocolatey

On Windows, `tools-smoke` also installs WinFSP before `image_format_smoke.py`:
the tool fakes the mount, but the mount path still checks that WinFSP is
installed.

Outside CI, tests skip when machine68k or a FUSE backend doesn't work. So that
a green job means its tests ran, `integration-tests` and `mount-tests` set
`AMIFUSE_REQUIRE_M68K=1`, and `mount-tests` also sets `AMIFUSE_REQUIRE_FUSE=1`.
With a variable set, `tests/integration/conftest.py` ends the run with exit
status 1 instead of skipping. Set them locally to make the same check.

The integration, tools-smoke and mount-tests jobs use upstream
`machine68k>=0.5.2`. It includes the opcode table over-read and JMP/CAS
fixes previously supplied by the `machine68k-amifuse` fork, and every
job, Windows included, installs its wheel from PyPI.

## Current Gaps

The following are still planned, not fully documented as standalone test
entry points yet:

- far-end file I/O coverage inside a filesystem that spans a partition
  larger than `4GiB` (`test_bundled_ffs.py` covers a small FFS partition
  that ends past 4 GiB)
- fuller long-run generated benchmark recipes
- ~~fixture-layout cleanup for `~/AmigaOS/AmiFuse/`~~ (resolved:
  `AMIFUSE_FIXTURE_ROOT` env var + fixture cascade in `tests/fixtures/paths.py`)
- ~~Windows integration tests pending machine68k upstream fixes~~ (resolved:
  fixes included in upstream machine68k 0.5.0)
