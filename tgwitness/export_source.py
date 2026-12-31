import shutil
import sqlite3
from array import array
from contextlib import contextmanager

from .store import WAL_SIZE_LIMIT, JournalSnapshot, Store

PAGE = 2000
CHOSEN_PAGE = 500
FREE_RESERVE = 256 * 1024**2
CHANGED = "The journal changed while the export was being prepared. Prepare the export again."


class JournalChanged(ValueError):
    pass


class FixedJournal(JournalSnapshot):
    def events(self):
        last, end = 0, self.head["seq"] if self.head else 0
        final = None
        while last < end:
            rows = self.connection.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT ?", (last, PAGE)).fetchall()
            if not rows:
                break
            for row in rows:
                final = Store.decode(row)
                yield final
            last = rows[-1]["seq"]
        if end and (final is None or final["seq"] != end or final["hash"] != self.head["hash"]):
            raise JournalChanged(CHANGED)

    def chosen(self, sequences):
        for start in range(0, len(sequences), CHOSEN_PAGE):
            page = list(sequences[start:start + CHOSEN_PAGE])
            rows = self.connection.execute("SELECT * FROM events WHERE seq IN (" + ",".join("?" * len(page))
                                           + ") ORDER BY seq", page).fetchall()
            if [row["seq"] for row in rows] != page:
                raise JournalChanged(CHANGED)
            for row in rows:
                yield Store.decode(row)

    def of_messages(self, keys, kinds):
        kinds = sorted(kinds)
        rows = self.connection.execute("SELECT seq,chat_id,message_id FROM events WHERE kind IN ("
                                       + ",".join("?" * len(kinds)) + ") ORDER BY seq", kinds)
        return array("q", (seq for seq, chat, message in rows if (chat, message) in keys))


@contextmanager
def fixed(store, through=None):
    if shutil.disk_usage(store.root).free < FREE_RESERVE + WAL_SIZE_LIMIT:
        raise ValueError("Not enough free disk space for a temporary export file. Free disk space, then prepare the "
                         "export again.")
    connection = sqlite3.connect(store.root / "journal.sqlite3", isolation_level=None)
    try:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        if through is None:
            head = connection.execute("SELECT seq,hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        else:
            head = connection.execute("SELECT seq,hash FROM events WHERE seq<=? ORDER BY seq DESC LIMIT 1",
                                      (int(through),)).fetchone()
        notes = connection.execute("SELECT coalesce(max(seq),0) FROM annotations").fetchone()[0]
        connection.execute("COMMIT")
        connection.execute("CREATE TEMP VIEW events AS SELECT * FROM main.events WHERE seq<=%d"
                           % (head["seq"] if head else 0))
        connection.execute("CREATE TEMP VIEW annotations AS SELECT * FROM main.annotations WHERE seq<=%d" % int(notes))
        connection.execute("PRAGMA query_only=ON")
        yield FixedJournal(connection, dict(head) if head else None, through)
    finally:
        connection.close()
