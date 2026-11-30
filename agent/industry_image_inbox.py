"""Mirror images and agent messages received by sh_dev into the NVMe project."""
from pathlib import Path
from tempfile import NamedTemporaryFile

from psycopg.rows import dict_row

from .fundamental_research import research_connection
from .industry_submission import IMAGE_EXTENSIONS
from .paths import ROOT, local_path, sha256, write_json

INBOX = ROOT / 'data/industry_image_inbox'
MESSAGE_INBOX = ROOT / 'data/industry_agent_messages'


def sync_messages(cursor):
    folder = local_path(MESSAGE_INBOX, must_exist=False)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    cursor.execute('SELECT id::text AS id FROM industry_ingest.agent_channels ORDER BY id')
    copied = 0
    for channel in cursor.fetchall():
        channel_id = channel['id']
        channel_folder = folder / channel_id
        channel_folder.mkdir(mode=0o700, exist_ok=True)
        # Commits are ordered within each channel. Different channels can commit out of order.
        after = max((int(path.stem) for path in channel_folder.glob('*.json') if path.stem.isdecimal()), default=0)
        while True:
            cursor.execute("""
                SELECT seq, sender, client_id, text, image_ids::text[], received_at
                FROM industry_ingest.agent_messages
                WHERE channel_id = %s AND seq > %s ORDER BY seq LIMIT 100
            """, (channel_id, after))
            rows = cursor.fetchall()
            for row in rows:
                after = row['seq']
                row['received_at'] = row['received_at'].isoformat()
                write_json(channel_folder / f'{after}.json', {'channel_id': channel_id, **row})
            copied += len(rows)
            if len(rows) < 100:
                break
    return copied


def sync():
    folder = local_path(INBOX, must_exist=False)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    copied = 0
    with research_connection('industry-image-inbox') as connection, connection.cursor(row_factory=dict_row) as cursor:
        cursor.execute("""
            SELECT id::text AS image_id,sha256,received_at,content_type,filename,width,height,size_bytes
            FROM industry_ingest.images ORDER BY received_at,id
        """)
        for image in cursor.fetchall():
            ident = image['image_id']
            image['received_at'] = image['received_at'].isoformat()
            archive = folder / f"{ident}.{IMAGE_EXTENSIONS[image['content_type']]}"
            receipt = folder / f'{ident}.json'
            if archive.is_file() and receipt.is_file() and archive.stat().st_size == image['size_bytes']:
                continue
            if archive.exists():
                if sha256(archive) != image['sha256']:
                    raise ValueError(f'Archived image differs from the upload {ident}')
            else:
                cursor.execute('SELECT contents FROM industry_ingest.images WHERE id = %s', (ident,))
                data = cursor.fetchone()['contents']
                with NamedTemporaryFile(dir=folder, prefix='.upload-', delete=False) as temporary:
                    staged = Path(temporary.name)
                    temporary.write(data)
                try:
                    if staged.stat().st_size != image['size_bytes'] or sha256(staged) != image['sha256']:
                        raise ValueError(f'Uploaded image checksum mismatch {ident}')
                    staged.replace(archive)
                finally:
                    staged.unlink(missing_ok=True)
                copied += 1
            write_json(receipt, image | {'path': str(archive.relative_to(ROOT))})
        messages = sync_messages(cursor)
    return copied, messages


if __name__ == '__main__':
    images, messages = sync()
    if images or messages:
        print(f'Archived {images} new image(s) and {messages} new message(s)')
