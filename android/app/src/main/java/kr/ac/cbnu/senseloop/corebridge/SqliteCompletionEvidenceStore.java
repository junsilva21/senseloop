package kr.ac.cbnu.senseloop.corebridge;

import android.database.Cursor;
import android.database.SQLException;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteStatement;

import com.senseloop.core.session.store.CompletionEvidenceStore;
import com.senseloop.core.session.store.StoredCompletion;

/**
 * 완료 근거의 SQLite 구현 (F3 FR-63). 규약은 CompletionEvidenceStore를 따른다.
 *
 * - 한 session_id에 행은 하나다(기본 키). 상태는 SEALED → FROZEN 또는 SEALED → LATE로만 바뀐다.
 *   바꾸는 UPDATE는 "state = 'SEALED'"인 행만 고치므로, 이미 FROZEN·LATE인 기록은 덮어쓰지 않는다.
 * - 각 메서드는 SQL 문 하나를 실행하고, 커밋된 뒤에 돌아온다. CompletionFreezer는 saveSealed()가 돌아온 직후의 시각을
 *   evidencePersistedOffsetMs로 쓰므로, 이 순서가 바뀌면 안 된다.
 * - 저장 실패는 IllegalStateException으로 던진다.
 */
public final class SqliteCompletionEvidenceStore implements CompletionEvidenceStore {
    private final CoreDatabase database;

    public SqliteCompletionEvidenceStore(CoreDatabase database) {
        if (database == null) throw new IllegalArgumentException("database");
        this.database = database;
    }

    @Override
    public synchronized void saveSealed(String sessionId, String sealedJson) {
        if (sessionId == null || sessionId.isEmpty() || sealedJson == null) {
            throw new IllegalArgumentException("sessionId·sealedJson");
        }
        SQLiteStatement st = db().compileStatement("INSERT INTO " + CoreDatabase.COMPLETIONS
                + " (session_id, state, sealed_json) VALUES (?, 'SEALED', ?)");
        try {
            st.bindString(1, sessionId);
            st.bindString(2, sealedJson);
            st.executeInsert();
        } catch (SQLException ex) {
            throw new IllegalStateException("이미 기록이 있거나 저장에 실패했다: " + sessionId, ex);
        } finally {
            st.close();
        }
    }

    @Override
    public synchronized void saveFrozen(String sessionId, String submissionJson, long evidencePersistedOffsetMs) {
        if (submissionJson == null) throw new IllegalArgumentException("submissionJson");
        finish(sessionId, "FROZEN", submissionJson, evidencePersistedOffsetMs);
    }

    @Override
    public synchronized void markLate(String sessionId, long evidencePersistedOffsetMs) {
        finish(sessionId, "LATE", null, evidencePersistedOffsetMs);
    }

    @Override
    public synchronized StoredCompletion load(String sessionId) {
        Cursor c = db().rawQuery("SELECT state, sealed_json, submission_json, evidence_persisted_offset_ms FROM "
                + CoreDatabase.COMPLETIONS + " WHERE session_id = ?", new String[] {sessionId});
        try {
            if (!c.moveToNext()) return null;
            return new StoredCompletion(sessionId, StoredCompletion.State.valueOf(c.getString(0)), c.getString(1),
                    SqliteObservationQueueStore.nullableString(c, 2), c.isNull(3) ? null : c.getLong(3));
        } finally {
            c.close();
        }
    }

    /** SEALED 행만 FROZEN·LATE로 바꾼다. 바뀐 행이 없으면 기록이 없거나 이미 끝난 것이다. */
    private void finish(String sessionId, String state, String submissionJson, long offsetMs) {
        int changed;
        SQLiteStatement st = db().compileStatement("UPDATE " + CoreDatabase.COMPLETIONS
                + " SET state = ?, submission_json = ?, evidence_persisted_offset_ms = ?"
                + " WHERE session_id = ? AND state = 'SEALED'");
        try {
            st.bindString(1, state);
            SqliteObservationQueueStore.bindNullable(st, 2, submissionJson);
            st.bindLong(3, offsetMs);
            st.bindString(4, sessionId);
            changed = st.executeUpdateDelete();
        } catch (SQLException ex) {
            throw new IllegalStateException("완료 근거 저장 실패: " + sessionId, ex);
        } finally {
            st.close();
        }
        if (changed != 1) throw new IllegalStateException("SEALED 기록이 없다: " + sessionId);
    }

    private SQLiteDatabase db() {
        return database.getWritableDatabase();
    }
}
