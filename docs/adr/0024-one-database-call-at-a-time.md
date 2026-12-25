# One database call at a time on the app's single connection

## Status

accepted

## Context & decision

The app opens one `SQLiteRepository`, so one SQLite connection, at startup (`backend/api.py`). FastAPI runs the plain
`def` routes in a pool of threads, so a page that loads several parts at once uses that connection from several threads
together. Statements from two threads interleaved on one connection fail (`sqlite3.InterfaceError: bad parameter or
other API misuse`) or hand one call another's rows. Because a connection sees its own uncommitted changes, a read in the
middle of another thread's `with self._connection:` transaction also sees that write half done.

Every method of `SQLiteRepository` holds a reentrant lock on its instance for as long as it runs
(`_one_call_at_a_time` in `backend/database.py`). Each call sees the database as it was before or after another call,
never during one. A method that calls another method takes the lock again, which a reentrant lock allows.

A connection per thread was the alternative. It was not chosen because the single connection already gives these
guarantees, and a connection per thread would have to rebuild each one:

- foreign keys, the row factory and date parsing are set once, on the one connection;
- an in-memory database stays one database, where each thread would open an empty one;
- `close()` closes the only connection, and waits for a call still running, instead of tracking connections that the
  threads of the pool open and drop;
- a transaction never waits on another connection's file lock, so the app cannot fail with "database is locked".

What it costs: two calls never run together. SQLite already runs one statement at a time on a connection, so the
calls lose little that they had before.

## Consequences

- A new method of `SQLiteRepository` is covered as long as it is a plain method. A `staticmethod`, `classmethod` or
  `property` is not wrapped, so it must not touch the connection.
- The lock protects one call, not a sequence of calls. A route that reads and then writes through two calls can still
  see another request's write in between, as before.
- Scripts that open their own `SQLiteRepository` (`python -m backend.history`, the import commands) use a separate
  connection. Between them and the app, SQLite's file lock and its busy timeout apply, as before.
