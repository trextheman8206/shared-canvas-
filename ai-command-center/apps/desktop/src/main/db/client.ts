import Database from 'better-sqlite3';
import { drizzle, type BetterSQLite3Database } from 'drizzle-orm/better-sqlite3';
import { migrate } from './migrations';
import * as schema from './schema';

export type Db = BetterSQLite3Database<typeof schema>;

export function openDatabase(file: string): { sqlite: Database.Database; db: Db } {
  const sqlite = new Database(file);
  sqlite.pragma('journal_mode = WAL');
  sqlite.pragma('foreign_keys = ON');
  sqlite.pragma('busy_timeout = 3000');
  migrate(sqlite);
  const db = drizzle(sqlite, { schema });
  return { sqlite, db };
}
