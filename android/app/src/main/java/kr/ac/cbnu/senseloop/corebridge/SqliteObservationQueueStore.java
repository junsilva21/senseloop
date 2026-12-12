package kr.ac.cbnu.senseloop.corebridge;

import android.database.Cursor;
import android.database.SQLException;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteStatement;

import com.senseloop.core.session.Phase;
import com.senseloop.core.session.queue.ObservationQueueStore;
import com.senseloop.core.session.queue.QueuedObservation;

import java.util.ArrayList;
import java.util.List;

/**
 * 관측 큐의 SQLite 구현 (F3 FR-92·95). 규약은 ObservationQueueStore를 따른다.
 *
 * - 키는 (session_id, event_id)이고 테이블의 기본 키다. 같은 키를 두 번 넣으면 SQLite가 거절하고, 이 클래스는 IllegalStateException을 던진다.
 * - update는 상태·시도 횟수·서버 응답 값만 바꾼다. 사건 본문·seq·원관측 시각·phase가 저장된 값과 다르면 아무것도 바꾸지 않고 예외를 던진다.
 * - 저장 실패(디스크 가득 참 등)는 IllegalStateException으로 바꿔 던진다. 조용히 넘어가지 않는다.
 */
public final class SqliteObservationQueueStore implements ObservationQueueStore {
    private static final String COLUMNS = "session_id, event_id, seq, phase, active_candidate, observed_at_epoch_ms, "
            + "event_json, state, failed_attempts, server_status, reason_code, qualification";

    private final CoreDatabase database;

    public SqliteObservationQueueStore(CoreDatabase database) {
        if (database == null) throw new IllegalArgumentException("database");
        this.database = database;
    }

    @Override
    public synchronized List<QueuedObservation> loadAll() {
        List<QueuedObservation> out = new ArrayList<QueuedObservation>();
        Cursor c = db().rawQuery("SELECT " + COLUMNS + " FROM " + CoreDatabase.OBSERVATIONS + " ORDER BY seq", null);
        try {
            while (c.moveToNext()) {
                out.add(new QueuedObservation(
                        c.getString(0), c.getString(1), c.getLong(2), Phase.valueOf(c.getString(3)),
                        c.getLong(4) != 0, c.getLong(5), c.getString(6),
                        QueuedObservation.State.valueOf(c.getString(7)), (int) c.getLong(8),
                        nullableString(c, 9), nullableString(c, 10), nullableString(c, 11)));
            }
        } finally {
            c.close();
        }
        return out;
    }

    @Override
    public synchronized void insert(QueuedObservation e) {
        SQLiteStatement st = db().compileStatement("INSERT INTO " + CoreDatabase.OBSERVATIONS + " (" + COLUMNS + ") "
                + "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)");
        try {
            st.bindString(1, e.getSessionId());
            st.bindString(2, e.getEventId());
            st.bindLong(3, e.getSeq());
            st.bindString(4, e.getPhase().name());
            st.bindLong(5, e.isActiveQualifiedCandidate() ? 1 : 0);
            st.bindLong(6, e.getObservedAtEpochMs());
            st.bindString(7, e.getEventJson());
            st.bindString(8, e.getState().name());
            st.bindLong(9, e.getFailedAttempts());
            bindNullable(st, 10, e.getServerStatus());
            bindNullable(st, 11, e.getReasonCode());
            bindNullable(st, 12, e.getQualification());
            st.executeInsert();
        } catch (SQLException ex) {
            throw new IllegalStateException("관측 저장 실패(이미 있는 키일 수 있음): " + e.getEventId(), ex);
        } finally {
            st.close();
        }
    }

    @Override
    public synchronized void update(QueuedObservation e) {
        int changed;
        SQLiteStatement st = db().compileStatement("UPDATE " + CoreDatabase.OBSERVATIONS
                + " SET state = ?, failed_attempts = ?, server_status = ?, reason_code = ?, qualification = ?"
                + " WHERE session_id = ? AND event_id = ? AND seq = ? AND phase = ? AND active_candidate = ?"
                + " AND observed_at_epoch_ms = ? AND event_json = ?");
        try {
            st.bindString(1, e.getState().name());
            st.bindLong(2, e.getFailedAttempts());
            bindNullable(st, 3, e.getServerStatus());
            bindNullable(st, 4, e.getReasonCode());
            bindNullable(st, 5, e.getQualification());
            st.bindString(6, e.getSessionId());
            st.bindString(7, e.getEventId());
            st.bindLong(8, e.getSeq());
            st.bindString(9, e.getPhase().name());
            st.bindLong(10, e.isActiveQualifiedCandidate() ? 1 : 0);
            st.bindLong(11, e.getObservedAtEpochMs());
            st.bindString(12, e.getEventJson());
            changed = st.executeUpdateDelete();
        } catch (SQLException ex) {
            throw new IllegalStateException("관측 상태 저장 실패: " + e.getEventId(), ex);
        } finally {
            st.close();
        }
        if (changed == 1) return;
        if (exists(e.getSessionId(), e.getEventId())) {
            throw new IllegalStateException("사건 본문과 원시각은 바꾸지 않는다: " + e.getEventId());
        }
        throw new IllegalStateException("없는 키: " + e.getEventId());
    }

    private boolean exists(String sessionId, String eventId) {
        Cursor c = db().rawQuery("SELECT 1 FROM " + CoreDatabase.OBSERVATIONS
                + " WHERE session_id = ? AND event_id = ?", new String[] {sessionId, eventId});
        try {
            return c.moveToNext();
        } finally {
            c.close();
        }
    }

    private SQLiteDatabase db() {
        return database.getWritableDatabase();
    }

    static void bindNullable(SQLiteStatement st, int index, String value) {
        if (value == null) st.bindNull(index);
        else st.bindString(index, value);
    }

    static String nullableString(Cursor c, int index) {
        return c.isNull(index) ? null : c.getString(index);
    }
}
