"""End-to-end check of a running Minium: watched folders, scanning, thumbnails, tags, notes, search,
manual and smart collections, missing-file detection, Remove from Library, on copies of sample images.

It drives the app the same way a user does and checks each step's effect on disk, not only the reply.
It only touches the copies it makes in the work folder. Standard library only, so it runs on any test machine.

Usage:
  1. Start Minium (source or a build) with an EMPTY library. The script refuses to run against a library
     that already has watched folders or files, so it can never change a real library.
  2. Minium listens on port 57433. To check the port:
       macOS:   lsof -nP -a -p <pid> -iTCP -sTCP:LISTEN
       Linux:   ss -ltnpH | grep '"Minium"'
       Windows: (Get-NetTCPConnection -State Listen -OwningProcess (Get-Process Minium).Id).LocalPort
  3. python scripts/check_e2e.py --url http://127.0.0.1:57433 --work <new empty folder>
     Leave out --work to use a new temporary folder.
"""
# Template from the tariq-project-standards skill. Keep the helpers; replace the marked section with the app's checks.
import argparse, hashlib, json, struct, sys, tempfile, time, urllib.error, urllib.parse, urllib.request, zlib
from pathlib import Path

# --- Fill in for this app ----------------------------------------------------------------------------
APP_NAME = 'Minium'
DEFAULT_URL = 'http://127.0.0.1:57433'
TAG_RED = 'e2e-red'      # Made-up tags, never real data
TAG_BLUE = 'e2e-blue'
NOTE = 'Made-up note for the end-to-end check.'
# -----------------------------------------------------------------------------------------------------

failures = []


def check(name, ok, detail=''):
    """Print PASS or FAIL for one step and remember failures."""
    print(('PASS ' if ok else 'FAIL ') + name + (f' -- {detail}' if detail and not ok else ''))
    if not ok:
        failures.append(name)


def call(path, body=None, timeout=120, method=None):
    """GET (no body) or POST JSON to the app's local API, or the given method. Returns (status, parsed JSON or text)."""
    data = None if body is None else json.dumps(body).encode()
    method = method or ('GET' if body is None else 'POST')
    req = urllib.request.Request(args.url.rstrip('/') + path, data=data, method=method,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(), e.code
    if raw[:8] == b'\x89PNG\r\n\x1a\n':
        return status, raw
    raw = raw.decode('utf-8', 'replace')
    try:
        return status, json.loads(raw)
    except ValueError:
        return status, raw


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def make_work_folder(path):
    """Use a new temporary folder, or the given one only if it's new or empty, so real files are never touched."""
    if path is None:
        return Path(tempfile.mkdtemp(prefix='check_e2e_'))
    work = Path(path)
    if work.exists() and any(work.iterdir()):
        sys.exit(f'Work folder must be new or empty: {work}')
    work.mkdir(parents=True, exist_ok=True)
    return work


def make_png(path, width, height, rgb):
    """Write a solid-colour PNG with the standard library only (made-up sample image)."""
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data) & 0xffffffff)
    row = b'\x00' + bytes(rgb) * width
    png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
           + chunk(b'IDAT', zlib.compress(row * height)) + chunk(b'IEND', b''))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)


def wait_for_scan(job_id, limit=120):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        status, st = call('/api/scan-status')
        if status == 200 and st.get('id') == job_id and not st.get('running'):
            return st
        time.sleep(0.5)
    return None


def tree_hashes(folder):
    return {str(p.relative_to(folder)): sha(p) for p in sorted(folder.rglob('*')) if p.is_file()}


def find(files, name):
    return next((f for f in files if f['filename'] == name), None)


parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
parser.add_argument('--url', default=DEFAULT_URL, help=f'Base URL of the running app (default {DEFAULT_URL})')
parser.add_argument('--work', help='New or empty work folder; default is a new temporary folder')
args = parser.parse_args()

work = make_work_folder(args.work)
print(f'Work folder: {work}')

# --- App checks --------------------------------------------------------------------------------------
lib = work / 'library'
make_png(lib / 'red.png', 64, 48, (200, 40, 40))
make_png(lib / 'nested' / 'blue.png', 40, 80, (40, 40, 200))
(lib / 'notes.txt').write_text('Not an image, must be ignored.\n', encoding='utf-8')
orig = tree_hashes(lib)

status, page = call('/')
check('UI page loads', status == 200 and APP_NAME in str(page), status)

# Safety guard: never run against a library that already has content.
_, roots = call('/api/roots')
_, existing = call('/api/files')
if roots or existing:
    sys.exit(f'Refusing to run: the library is not empty ({len(roots)} folders, {len(existing)} files). '
             'Start the app with an empty library.')

status, reply = call('/api/roots', {'path': str(lib), 'recursive': True})
check('Add watched folder', status == 200 and reply.get('job_id'), reply)
root_id = reply['root']['id']
st = wait_for_scan(reply['job_id'])
check('Scan finishes without error', st is not None and not st.get('error'), st)
check('Scan log reports the result', st is not None and any('Done in' in line for line in st['lines']), st)

_, files = call(f'/api/files?root_id={root_id}')
names = sorted(f['filename'] for f in files)
check('Scan finds both images, recursively, and skips the text file', names == ['blue.png', 'red.png'], names)
red, blue = find(files, 'red.png'), find(files, 'blue.png')
check('Image size is read', red and (red['width'], red['height']) == (64, 48), red)

status, thumb = call(f'/api/thumbnails/{red["id"]}.png')
check('Thumbnail is served as a PNG', status == 200 and isinstance(thumb, bytes), status)

status, rec = call(f'/api/files/{red["id"]}', {'tags': [TAG_RED, TAG_BLUE], 'notes': NOTE}, method='PATCH')
check('Tags and notes save', status == 200 and sorted(rec.get('tags', [])) == sorted([TAG_RED, TAG_BLUE]) and rec.get('notes') == NOTE, rec)
call(f'/api/files/{blue["id"]}', {'tags': [TAG_BLUE]}, method='PATCH')
_, tags = call('/api/tags')
counts = {t['name']: t['count'] for t in tags}
check('Tag list counts files', counts.get(TAG_RED) == 1 and counts.get(TAG_BLUE) == 2, counts)

_, hits = call('/api/files?q=' + urllib.parse.quote('made-up note'))
check('Search finds notes', [f['filename'] for f in hits] == ['red.png'], hits)
_, hits = call(f'/api/files?tag={TAG_BLUE}')
check('Tag filter', sorted(f['filename'] for f in hits) == ['blue.png', 'red.png'], hits)

status, manual = call('/api/collections', {'name': 'E2E manual'})
check('Create manual collection', status == 200 and manual.get('id'), manual)
call(f'/api/collections/{manual["id"]}/files', {'file_ids': [blue['id']]})
_, members = call(f'/api/files?collection_id={manual["id"]}')
check('Add file to manual collection', [f['filename'] for f in members] == ['blue.png'], members)
call(f'/api/collections/{manual["id"]}/files/{blue["id"]}', method='DELETE')
_, members = call(f'/api/files?collection_id={manual["id"]}')
check('Remove file from manual collection', members == [], members)

status, smart = call('/api/collections', {'name': 'E2E smart', 'type': 'smart',
                                           'tag_filter': {'tags': [TAG_RED, TAG_BLUE], 'match': 'all'}})
check('Create smart collection', status == 200 and smart.get('id'), smart)
_, members = call(f'/api/files?collection_id={smart["id"]}')
check('Smart collection matches "all" tags', [f['filename'] for f in members] == ['red.png'], members)
status, _ = call(f'/api/collections/{smart["id"]}/files', {'file_ids': [blue['id']]})
check('Smart collection rejects manual adds', status == 400, status)
call(f'/api/files/{blue["id"]}', {'tags': [TAG_BLUE, TAG_RED]}, method='PATCH')
_, members = call(f'/api/files?collection_id={smart["id"]}')
check('Smart collection updates live after a tag edit', len(members) == 2, members)

check('Source images unchanged after tagging', tree_hashes(lib) == orig)

# Move a copy out of the watched folder, rescan, and move it back.
moved = work / 'blue-moved.png'
(lib / 'nested' / 'blue.png').rename(moved)
_, reply = call(f'/api/roots/{root_id}/rescan', {})
wait_for_scan(reply['job_id'])
_, rec = call(f'/api/files?root_id={root_id}&status=missing')
check('Moved file is flagged missing, not removed', [f['filename'] for f in rec] == ['blue.png']
      and sorted(rec[0]['tags']) == sorted([TAG_BLUE, TAG_RED]), rec)
moved.rename(lib / 'nested' / 'blue.png')
_, reply = call(f'/api/roots/{root_id}/rescan', {})
wait_for_scan(reply['job_id'])
_, rec = call(f'/api/files?root_id={root_id}&status=missing')
check('File is found again after it comes back', rec == [], rec)

status, _ = call(f'/api/files/{red["id"]}', method='DELETE')
_, files = call(f'/api/files?root_id={root_id}')
check('Remove from Library stops tracking the file', status == 200 and not find(files, 'red.png'), files)
check('Remove from Library leaves the file on disk', (lib / 'red.png').is_file())

for c in (manual, smart):
    call(f'/api/collections/{c["id"]}', method='DELETE')
status, _ = call(f'/api/roots/{root_id}', method='DELETE')
_, roots = call('/api/roots')
check('Remove watched folder', status == 200 and roots == [], roots)
check('Source images unchanged at the end, nothing added to the folder', tree_hashes(lib) == orig,
      tree_hashes(lib))
# -----------------------------------------------------------------------------------------------------

print(f'RESULT: {"FAIL" if failures else "PASS"} ({len(failures)} failed)')
sys.exit(1 if failures else 0)
