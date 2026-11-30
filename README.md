# AmiFUSE

Mount Amiga filesystem images on macOS/Linux/Windows using native AmigaOS filesystem handlers via FUSE.

AmiFUSE runs actual Amiga filesystem drivers (like PFS3) through m68k CPU emulation, allowing you to read Amiga hard disk images without relying on reverse-engineered implementations.

Read-write access is supported on macOS and Linux. Writable Windows mounts
remain experimental because of the [known Windows write
limitations](#known-windows-write-limitations) below. Mounts are read-only
by default on every platform; use `--write` to enable writes.

![amifuse](https://raw.githubusercontent.com/reinauer/AmiFUSE/main/Docs/amifuse.png)

## Requirements

- **macOS**: [macFUSE](https://osxfuse.github.io/) 5.3.3 or newer
- **Linux**: FUSE for Linux
- **Windows**: [WinFSP](https://winfsp.dev/)
- **Python 3.11+**
- **7z**: Required for `make unpack` (install via `brew install p7zip` on macOS)
- A **filesystem handler**: e.g. [pfs3aio](https://aminet.net/package/disk/misc/pfs3aio) (or use `make download`)

## Installation

### Quick install (recommended)

The bootstrap scripts handle everything: Python, FUSE provider, virtual
environment, pip dependencies, and `amifuse doctor --fix`.

```bash
git clone https://github.com/reinauer/AmiFUSE.git
cd AmiFUSE
```

**Windows (PowerShell):**

```powershell
.\tools\install-windows.ps1
```

**macOS / Linux:**

```bash
./tools/install.sh
```

### From source (for development)

Use this if you are contributing to the project or need a custom setup.

```bash
git clone https://github.com/reinauer/AmiFUSE.git
cd AmiFUSE

python3 -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate

pip install -e .                     # Install AmiFUSE
pip install -e '.[windows]'         # Windows only: adds pystray + Pillow for tray/shell integration
```

machine68k 0.5.2 publishes wheels on PyPI for Python 3.11--3.15 on
Windows x64, macOS (Intel and Apple silicon) and Linux x86-64, so those
need no native compiler; other platforms build it from source. The
Windows installer installs the wheel only, never the source archive.

### macOS-specific

Install macFUSE 5.3.3 or newer from https://osxfuse.github.io/ or via
Homebrew/MacPorts. Earlier releases can crash because they initialize
DiskArbitration and CoreFoundation state before daemonizing:

```bash
# Homebrew
brew install --cask macfuse

# MacPorts
port install macfuse +fs_link
```

You may need to reboot and allow the kernel extension in System Preferences > Security & Privacy.

### Linux-specific

```bash
# Debian/Ubuntu
sudo apt install fuse libfuse-dev

# Fedora
sudo dnf install fuse fuse-devel
```

### Running from source (without installing)

To run AmiFUSE directly from a local checkout (useful for development/debugging):

```bash
python3 -m amifuse mount disk.hdf
```

## Quick Start

To download a test PFS3 disk image and the pfs3aio handler:

```bash
make download   # Downloads pfs.7z and pfs3aio to Downloads/
make unpack     # Extracts pfs.hdf and copies pfs3aio to current directory
```

Then mount with:

```bash
# macOS: auto-mounts to /Volumes/<partition_name>, uses embedded driver from RDB
amifuse mount pfs.hdf

# Linux: requires explicit mountpoint
mkdir -p ./mnt
amifuse mount pfs.hdf --mountpoint ./mnt

# Stay attached to the terminal if you want Ctrl+C to unmount
amifuse mount pfs.hdf --interactive
```

To compare this checkout against `../amifuse-0.2` using the bundled `pfs.hdf`
and `pfs3aio`, run:

```bash
make bench-pfs
```

This benchmark bypasses macFUSE and measures the handler startup time, a full
recursive directory walk equivalent to `find`, and a small set of file reads.
You can override the defaults with `PFS_BENCH_BASELINE`, `PFS_BENCH_IMAGE`,
`PFS_BENCH_DRIVER`, and `PFS_BENCH_REPEAT`.

## Usage

See [shared disk sessions](Docs/disk-session.md) for image locking,
ownership and device compatibility policies.

amifuse uses subcommands for different operations:

```bash
amifuse inspect <image>                    # Inspect RDB partitions
amifuse mount <image>                      # Mount a filesystem
amifuse unmount <mountpoint>               # Unmount a filesystem
amifuse format <image> <partition> [name]  # Format a hard disk partition
amifuse format <floppy.adf> <name>         # Format a floppy image
amifuse doctor                             # Check dependencies and configuration
amifuse register                           # Add Windows Explorer context menu entries
amifuse unregister                         # Remove Windows Explorer context menu entries
```

### Inspecting Disk Images

View partition information and embedded filesystem drivers:

```bash
# Show partition summary
amifuse inspect /path/to/disk.hdf

# Show full partition details
amifuse inspect --full /path/to/disk.hdf
```

| Argument | Description |
|----------|-------------|
| `image` | Path to the RDB image file |
| `--block-size` | Block size in bytes (default: auto-detect or 512) |
| `--full` | Show full partition details |

### Mounting Filesystems

```bash
amifuse mount /path/to/disk.hdf
```

| Argument | Required | Description |
|----------|----------|-------------|
| `image` | Yes | Path to the Amiga hard disk image file |
| `--driver` | No | Path to filesystem handler binary (default: RDB, your drivers folder, then the bundled FastFileSystem for DOS0-7, or os9-rbf-handler for OS-9; see [Bundled FastFileSystem](#bundled-fastfilesystem) and [OS-9 disks](#os-9-disks)) |
| `--mountpoint` | macOS/Windows: No, Linux: Yes | Mount location (macOS: `/Volumes/<partition>`, Windows: first free drive letter) |
| `--partition` | No | Partition name (e.g., `DH0`) or index (default: first partition). A repeated name is renamed as AmigaOS renames it, so a second `DH0` is `DH0.1`; a partition marked not to mount takes its name after those that mount |
| `--block-size` | No | Override block size (default: auto-detect or 512) |
| `--volname` | No | Override the volume name shown in Finder |
| `--daemon` | No | Detach after mounting (default on macOS/Linux) |
| `--interactive` / `--foreground` | No | Stay attached to the terminal; Ctrl+C unmounts |
| `--debug` | No | Enable debug logging of FUSE operations |
| `--profile` | No | Enable cProfile profiling and write stats to `profile.txt` on exit |
| `--write` | No | Enable read-write mode (experimental on Windows) |
| `--icons` | No | Convert Amiga .info icons to native icons (experimental, macOS only) |

Mount lifecycle:

- macOS and Linux default to daemon mode. The mount keeps running after the
  command returns, and you normally tear it down with `amifuse unmount
  <mountpoint>`.
- `--interactive` / `--foreground` keeps AmiFUSE attached to the terminal.
  Use this for debugging or when you want `Ctrl+C` to unmount from the same
  shell.
- Windows defaults to daemon mode. Double-click `.hdf`/`.adf` files to mount
  and open Explorer (requires `amifuse register`). Unmount from the system
  tray icon or with `amifuse unmount <drive>:`. The WinFSP "Eject" action
  does not perform a clean unmount — use the tray or CLI instead.
- `--profile` implies interactive mode.

### Physical disks on Windows

With WinFsp installed, AmiFUSE can open a USB CF/SD card or other physical
disk directly using its `\\.\PhysicalDriveN` device name. Open **PowerShell
as Administrator**, then identify the disk by its name and size:

```powershell
Get-Disk | Format-Table Number, FriendlyName, BusType, Size
```

Find the CF card by its **FriendlyName**, **USB** bus type, and **Size**.
The **Number** column determines the device path: disk **2** is
`\\.\PhysicalDrive2`, disk **3** is `\\.\PhysicalDrive3`, and so on.
If you are unsure which disk is the card, compare the command's output with
the reader unplugged and then plugged in, before mounting it.

For example, if the CF card is disk **2**, inspect its Amiga partitions and
mount `DH0` at an unused drive letter:

```powershell
amifuse inspect '\\.\PhysicalDrive2'
amifuse mount '\\.\PhysicalDrive2' --partition DH0 --mountpoint R:
amifuse unmount R:
```

The single quotes are PowerShell quoting; they are not part of the device name.

Elevated drive-letter mounts use the Windows mount manager, making `R:`
visible in normal Explorer windows and unelevated applications. This also
applies to image files mounted from an Administrator shell. Ordinary
unelevated image mounts keep their existing per-session drive letters.
You can explicitly request the global form with `--mountpoint '\\.\R:'`;
this requires Administrator privileges. Both forms refer to the same drive
for `amifuse unmount`.

The drive letter must be unused in both the Administrator shell and the
normal desktop session. An elevated process cannot detect drive mappings
that exist only in the normal session, such as network or `subst` drives;
those mappings take precedence over a global drive with the same letter
in that session, so Explorer would continue to show the existing drive.

Run `amifuse unmount R:` from an Administrator shell for an elevated mount.
The normal desktop tray cannot reliably discover or unmount elevated mounts,
even though Explorer can access their files. Global visibility does not
change file permissions or grant the tray access to elevated control events.

On Windows, the mount root grants write access only to the mounting account.
If you elevate using a different administrator account, your normal desktop
account can read and list the mounted files but does not gain root write access.

Mounts are read-only by default. To enable writes to the card itself:

```powershell
amifuse mount '\\.\PhysicalDrive2' --partition DH0 --mountpoint R: --write
```

Use the actual disk number and partition name from the commands above.
Cancel any Windows prompt to initialize or format the Amiga disk.

AmiFUSE holds a global Windows process lock for the physical disk until
its last stream closes. This excludes other AmiFUSE/vamos sessions even
when a disk driver does not enforce exclusive handle sharing. It does not
exclude unrelated raw-disk tools.
Writable mounts also lock and dismount Windows volumes identified on that disk;
close applications using those volumes first. If a required lock fails,
the mount fails before AmiFUSE writes to the disk. Before unplugging the card,
run `amifuse unmount R:` from an Administrator shell. This requests WinFsp
shutdown and waits for handler flushing and disk cleanup. A timeout or flush
failure is reported as an error; the unmount request never falls back to
force-killing the process.
Check the mount log and wait for a successful unmount before removing the card.
On Windows, flushing the root directory or the volume waits for pending close
callbacks; a flush of any other directory waits for nothing, so do not rely on
flushing a file's own folder. Neither flushes data buffered by an open file:
applications must flush each open file itself (for example, with
`FlushFileBuffers`) before relying on its data being stored. Closing a file is
asynchronous; a successful close alone does not mean its pending metadata has
reached the image.
No extra pywin32 dependency is required.

### Formatting

`amifuse format` erases a partition or a floppy image without asking, using the
filesystem driver `mount` would use. Name a partition on a hard disk image, and
only the new volume name for a floppy image, which has no partitions:

```bash
amifuse format disk.hdf DH0 Work
amifuse format floppy.adf Work
amifuse format floppy.adf Work --dos-type DOS3
```

A floppy image is a file of 901120 (DD) or 1802240 (HD) bytes. `format` keeps the
DOS type in its block 0 unless `--dos-type` (DOS0 to DOS7) gives another. An
all-zero file of those sizes, for example from
`dd if=/dev/zero of=floppy.adf bs=512 count=1760`, has no DOS type and gets DOS0
unless `--dos-type` says otherwise. Only `format` accepts such a file: format it
before using it with any other command. A file of those sizes with an RDB is
treated as a hard disk image; one with other contents is formatted only with
`--dos-type`, since nothing shows that it holds a floppy.

### Diagnosing Issues

`amifuse doctor` checks that all dependencies (Python, FUSE provider, handlers)
are correctly installed and configured.

```bash
amifuse doctor            # Human-readable report
amifuse doctor --json     # Machine-readable JSON output
amifuse doctor --fix      # Auto-fix what it can (PATH, shell registration)
```

### Examples

```bash
# macOS: Mount using embedded filesystem driver from RDB (simplest)
amifuse mount disk.hdf

# macOS: Mount with explicit driver
amifuse mount pfs.hdf --driver pfs3aio

# Mount a specific partition by name
amifuse mount multi-partition.hdf --partition DH0

# Mount a specific partition by index
amifuse mount multi-partition.hdf --partition 2

# Linux: Explicit mountpoint required
mkdir -p ./mnt
amifuse mount disk.hdf --mountpoint ./mnt

# Mount an ADF floppy image (uses the bundled FastFileSystem for DOS0-7)
amifuse mount workbench.adf

# Enable native icons (macOS only, converts Amiga .info files)
amifuse mount disk.hdf --icons

# Keep the mount attached for debugging
amifuse mount disk.hdf --interactive

# Browse the filesystem
ls /Volumes/PDH0   # macOS
ls ./mnt           # Linux

# Unmount a daemon mount when done
amifuse unmount /Volumes/PDH0   # macOS
amifuse unmount ./mnt           # Linux
```

Different, nonoverlapping RDB partitions in one image can be mounted in
separate sessions concurrently, including with `--write`. Read-only sessions
can also share the same partition. A writable session excludes all other
access to its partition, and whole-image sessions exclude partition mounts.
Each handler is restricted to its selected partition; physical disks, ADFs,
ISOs and OS-9 disks without an RDB retain whole-device or whole-image locking.

Without `--partition`, a session uses the first partition, so it can run
alongside sessions on other partitions. Whole-image sessions are ADF, ISO,
OS-9 disk and physical-disk sessions, and sessions from tools that lock the entire file.
On platforms without byte-range locks (for example 32-bit Linux and the BSDs),
every session locks the whole image.

## Additional Tools

### rdb-inspect

Inspect RDB (Rigid Disk Block) images to view partition information and embedded filesystem drivers.

```bash
# Show partition summary
rdb-inspect /path/to/disk.hdf

# Show full partition details
rdb-inspect --full /path/to/disk.hdf

# Output as JSON
rdb-inspect --json /path/to/disk.hdf

# Extract embedded filesystem driver #0 to a file
rdb-inspect --extract-fs 0 --out pfs3.bin /path/to/disk.hdf
```

| Argument | Description |
|----------|-------------|
| `image` | Path to the RDB image file |
| `--block-size` | Block size in bytes (default: auto-detect or 512) |
| `--full` | Show full partition details |
| `--json` | Output parsed RDB as JSON |
| `--extract-fs N` | Extract filesystem entry N (0-based), the report's `FS #N`, to a file |
| `--out` | Output path for extracted filesystem (default: auto-derived) |

### driver-info

Inspect Amiga filesystem handler binaries to verify they can be relocated and display segment information.

```bash
# Inspect a filesystem handler
driver-info pfs3aio

# Use a custom base address
driver-info --base 0x200000 pfs3aio
```

| Argument | Description |
|----------|-------------|
| `binary` | Path to the filesystem handler binary |
| `--base` | Base address for relocation (default: 0x100000) |
| `--padding` | Padding between segments when relocating |

## Supported Image Formats

- **HDF/RDB** - Hard disk images with Rigid Disk Block. Filesystem drivers can be embedded in the RDB or specified via `--driver`. An FFS/OFS partition whose RDB has no driver for its DOS type uses the [bundled FastFileSystem](#bundled-fastfilesystem).
- **Emu68-style MBR images** - Disk images with MBR partition table containing an RDB partition, as used by Emu68 on Raspberry Pi.
- **OS-9 RBF disks** - OS-9/6809, OS-9/68k and OS-9000 disks and floppies without an RDB, including CoCo hard disks in the half-sector layout and PC OS-9000 disks with a boot sector or an MBR; see [OS-9 disks](#os-9-disks).
- **ADF** - Amiga Disk File floppy images (DD and HD). ADFs contain no driver, so DOS0-7 floppies use the [bundled FastFileSystem](#bundled-fastfilesystem) unless your drivers folder holds your own. A blank file of a floppy's size can be [formatted](#formatting) into one.

## Supported Filesystems

Currently tested with:
- **FFS/OFS** (Fast/Old File System) via the bundled [FastFileSystem](https://github.com/reinauer/FastFileSystem) for DOS0-7, or your own `L:FastFileSystem` from Workbench (tested with 3.2), which wins when present
- **CDFileSystem** via `L:CDFileSystem` from Workbench (tested with 3.2)
- **PFS3** (Professional File System 3) via [pfs3aio](https://github.com/tonioni/pfs3aio) handler
- **SFS** (Smart File System 1.279) via [SmartFileSystem](https://aminet.net/package/disk/misc/SFS) handler
- **BFFS** (Berkeley Fast File System) via Chris Hooper's [BFFSFilesystem](https://github.com/cdhooper/bffs) handler
- **ODFileSystem** (Optical Disc Filesystem) via Stefan Reinauer's [ODFileSystem](https://github.com/reinauer/ODFileSystem) handler
- **OS-9 RBF** (OS-9/6809, OS-9/68k and OS-9000, both byte orders) via Chris Hooper's [os9-rbf-handler](https://github.com/cdhooper/amiga_os9_rbf_handler); see [OS-9 disks](#os-9-disks)

Other Amiga filesystem handlers may work but have not been tested. Reports are
welcome.

## OS-9 disks

[`os9-rbf-handler`](https://github.com/cdhooper/amiga_os9_rbf_handler), an
AmigaOS filesystem handler for OS-9 RBF disks, reads and writes OS-9/6809
(including NitrOS-9), OS-9/68k and OS-9000 disks of either byte order.
AmiFUSE does not bundle it, and needs release 1.1 or later: it refuses an
older one in your drivers folder, and warns about one given with `--driver`,
because release 1.0 numbered its DOS types differently. To install it,
download the archive of the latest release from its
[releases page](https://github.com/cdhooper/amiga_os9_rbf_handler/releases), e.g. `os9_rbf_handler_1.1.lha`, and copy the
handler from it into your drivers folder. The file must be named exactly
`os9-rbf-handler`, and the folder may not exist yet:

```bash
# macOS / Linux
7z x os9_rbf_handler_1.1.lha          # or: lha x os9_rbf_handler_1.1.lha
mkdir -p ~/.local/share/amifuse/drivers
cp os9_rbf_handler_1.1/os9-rbf-handler ~/.local/share/amifuse/drivers/
```

```powershell
# Windows
7z x os9_rbf_handler_1.1.lha
New-Item -ItemType Directory -Force "$env:LOCALAPPDATA\amifuse\drivers"
Copy-Item os9_rbf_handler_1.1\os9-rbf-handler "$env:LOCALAPPDATA\amifuse\drivers\"
```

The handler in release 1.1 has the SHA-256
`85412c9a9b1692ddb9d77a06eb4a5619e96c013b8bffbabc794f4f1be7fcade0`.
`amifuse inspect <image>` on an OS-9 disk then names the handler it found.
Instead of installing it, you can also give the handler with `--driver`.

- **RDB partitions** of DOS type `OS9\0` (OS-9/6809), `OS9\1` (OS-9/68k),
  `OS9\2` (OS-9000 big-endian) or `OS9\3` (OS-9000 little-endian) use the
  handler stored in the RDB, or else the one in your drivers folder. The
  handler detects the format of the disk when it mounts it; the DOS type
  only chooses what `amifuse format` writes. These are the numbers of
  handler release 1.1; release 1.0 numbered OS-9/68k `OS9\0` and OS-9000
  `OS9\1` (big-endian) and `OS9\2` (little-endian), so give a partition
  made for 1.0 its new DOS type before formatting it.
- **Disks without an RDB** are recognized by their contents: an OS-9/6809
  or OS-9/68k identification sector or an OS-9000 ID block at the start of
  the image, an OS-9/6809 disk in the CoCo half-sector layout (each
  256-byte sector in the first half of a 512-byte block), an OS-9000 ID
  block after a PC boot sector (PC OS-9000 floppies), or any of these in
  an MBR partition (PC OS-9000 hard disks). `inspect` lists what it finds.
  When an MBR holds several OS-9 volumes, choose one with `--partition`
  and its MBR entry number (0-3) or its volume name.

```bash
amifuse inspect os9000.img
amifuse mount os9000.img --mountpoint ./mnt --write
amifuse ls os9floppy.img --driver ./os9-rbf-handler
```

OS-9 names are case-insensitive for a-z, as on OS-9. `amifuse format`
formats RDB partitions only: it refuses an OS-9 disk without an RDB, which
has to be formatted with OS-9 tools or from AmigaOS.

## Bundled FastFileSystem

AmiFUSE ships Stefan Reinauer's [FastFileSystem](https://github.com/reinauer/FastFileSystem)
(release `v0.2`, an early version) for FFS/OFS volumes that carry no driver of
their own. It supports DOS0-DOS7, long file names included. Like the
FastFileSystem of AmigaOS 3.2, it shortens a name longer than the volume takes
(30 bytes, or 106 with long file names) whenever it creates, renames, opens or
deletes a file. Two names that share their first 30 (or 106) bytes are
therefore the same file: writing the second overwrites the first, and deleting
either deletes it.

Without `--driver`, AmiFUSE picks the driver in this order:

1. The driver in the RDB for the partition's exact DOS type. If that driver is
   damaged, AmiFUSE stops and asks for `--driver` instead of using another. It
   also stops when part of the RDB's driver list is unreadable and may hide
   the partition's driver. A driver the RDB holds for a different DOS type is
   not used, as on an Amiga, where the FFS in ROM then serves the partition.
2. `FastFileSystem` in your drivers folder (`%LOCALAPPDATA%\amifuse\drivers` on
   Windows, `~/.local/share/amifuse/drivers` elsewhere), for DOS0-DOS7. Place
   the one from AmigaOS 3.2 there to use it instead of the bundled one.
3. The bundled FastFileSystem, for DOS0-DOS7.

For OS-9 volumes (`OS9\0`-`OS9\3`, and OS-9 disks without an RDB), step 2
looks for `os9-rbf-handler` in your drivers folder instead, and there is no
step 3; see [OS-9 disks](#os-9-disks).

The mount banner, `amifuse doctor` and `amifuse inspect` name the driver in use;
`inspect` names it for an ADF and for each partition of a hard disk image.

The handler ships in `amifuse/drivers/` as the release asset
`FastFileSystem.OS3`, unchanged, with its licence (`FastFileSystem.OS3.LICENSE`,
BSD-2-Clause) and provenance (`FastFileSystem.OS3.json`: repository, tag, commit,
size, sha256, covered DOS types and the build). To move to a new release, replace
the asset and the licence, and update the provenance file; the unit tests check
that the three agree. Messages from `doctor`, `inspect` and failed mounts take the
covered DOS types from the provenance file. If `dos_types` changes, also update
the ranges written out in the `--driver` help in `amifuse/fuse_fs.py` and in this
README (the `--driver` row, the ADF example, Supported Image Formats, Supported
Filesystems and this section), and in `TESTING.md`; the unit tests check the help
and the README against the provenance file.

## Icon Support

The `--icons` flag enables conversion of Amiga `.info` icon files to native Finder icons:

- Folder and file icons from `.info` files are displayed in Finder
- Supports Traditional, NewIcons, and GlowIcons formats
- The `.info` files are hidden in directory listings
- Volume icons are displayed on the Desktop

*** This feature is experimental and macOS-only. ***

## Windows Shell Integration

On Windows, AmiFUSE can integrate with Explorer for double-click mounting,
right-click context menus, and a system tray mount manager.

### Context menu registration

```bash
amifuse register      # Add "Mount with AmiFUSE" to .hdf/.adf context menus
amifuse unregister    # Remove the context menu entries
```

Registration writes to `HKCU` (current user only) — no administrator privileges
are required.

After registering:

- **Double-click** an `.hdf` or `.adf` file to mount it and open Explorer at the
  mounted drive
- **Right-click** for "Mount with AmiFUSE" (read-only) or "Mount Read-Write with
  AmiFUSE"

### Tray mount manager

When a filesystem is mounted in daemon mode on Windows, the `amifuse-tray`
helper appears in the system tray. From the tray icon you can see active mounts
and unmount them cleanly. Each mount shows its drive letter, image name, and
provides Inspect/Unmount actions.

The tray requires optional dependencies: install them with
`pip install amifuse[windows]` (provides pystray and Pillow).

### Removing shell integration

```bash
amifuse unregister
```

Or use the installer's uninstall mode:

```powershell
.\tools\install-windows.ps1 -Uninstall
```

## Notes

- The filesystem is mounted **read-only** by default; use `--write` for
  read-write access. Writable Windows mounts remain experimental.
- macOS and Linux default to daemon mode; use `--interactive` if you want
  Ctrl+C to unmount from the same terminal
- Use `amifuse unmount <mountpoint>` to tear down daemon mounts
- Windows defaults to daemon mode; unmount via the system tray icon or
  `amifuse unmount <mountpoint>`
- macOS Finder/Spotlight indexing is automatically disabled to improve performance
- First directory traversal may be slow as the handler processes each path; subsequent accesses are cached
- Above 16 MiB, `amifuse write` first copies its source to a temporary file,
  so a large write needs free space for the whole source in the temporary
  directory (`TMPDIR`, else `TEMP` or `TMP`; Windows normally sets `TEMP`) as
  well as room in the image. If it runs short, the write stops with "cannot
  copy the source to a temporary file" (`HANDLER_ERROR` with `--json`) before
  the image is touched. A temporary directory on tmpfs, as `/tmp` often is,
  also holds the copy in RAM. Setting `TMPDIR` to an existing directory on a
  larger disk gets around both.
- Files of 2 GiB and more need a handler that answers the AmigaOS 4 64 bit
  packets, such as pfs3aio built with `LARGE_FILE_SIZE=1`; with other handlers
  a file ends at 2 GiB - 1. That limit is the packets', not the volume's. A
  handler with the 64 bit position packets but no 64 bit Examine, as
  SmartFilesystem, keeps sizes in 32 bits and ends files at
  4 GiB - 64 KiB - 3. A pfs3aio large file volume whose large file flag is off
  ends files at 4 GiB - 1, and a larger `amifuse write` fails there with "disk
  full", after an existing destination was emptied.

### Known Windows write limitations

Writable Windows mounts remain experimental while these WinFsp-related
issues are open. Use read-only mounts for irreplaceable media, or work on
a backup image when testing writes.

- [#424](https://github.com/reinauer/AmiFUSE/issues/424): deleting through a
  handle that renamed a file can delete a different file created at the
  old name when WinFsp delivers closes late. The proposed upstream fix,
  [WinFsp #704](https://github.com/winfsp/winfsp/pull/704), has not shipped.
- [#438](https://github.com/reinauer/AmiFUSE/issues/438): a delete-on-close
  open can incorrectly report success for a delete-protected object when
  another open handle previously renamed its object away from that name.
  The protected object remains on disk.
- [#437](https://github.com/reinauer/AmiFUSE/issues/437): WinFsp builds that
  include the proposed current-name fix need a corresponding AmiFUSE
  compatibility change. Do not assume a custom WinFsp build with that
  patch is safe with this release.

These limitations concern writable Windows mounts. They do not apply to
the FUSE-free file commands, read-only mounts, or the macOS and Linux FUSE
interfaces.
