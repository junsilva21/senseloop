package kr.ac.cbnu.senseloop.corebridge;

import android.database.Cursor;
import android.database.SQLException;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteStatement;

import com.senseloop.core.research.ResearchStatusReporter;
import com.senseloop.core.research.ResearchUpload;
import com.senseloop.core.research.ResearchUploadStore;

import java.util.ArrayList;
import java.util.List;

/**
 * Research 업로드 큐의 SQLite 구현 (F3 FR-76·80·82). 규약은 ResearchUploadStore를 따른다.
 *
 * - 키는 measurement_id(센서·원 timestamp)이고 테이블의 기본 키다. 앱별 영속 중복키 역할을 한다(FR-76).
 * - update는 상태 관련 열만 바꾼다. 요청 값·clientUploadId·seq·세션·원측정 시각이 저장된 값과 다르면 바꾸지 않고 예외를 던진다.
 * - 각 메서드는 SQL 문 하나를 실행하고 커밋 뒤에 돌아온다. 그래서 SENDING 표시는 요청을 보내기 전에 파일에 남는다.
 */
public final class SqliteResearchUploadStore implements ResearchUploadStore, ResearchStatusReporter.Store {
    private static final String COLUMNS = "measurement_id, client_upload_id, seq, session_id, sensor, mac, temp, co2, "
            + "time_unix, rssi, measured_at_epoch_ms, state, failed_attempts, status_revision, status_at_epoch_ms, "
            + "record_id, error_detail";

    private final CoreDatabase database;

    public SqliteResearchUploadStore(CoreDatabase database) {
        if (database == null) throw new IllegalArgumentException("database");
        this.database = database;
    }

    @Override
    public synchronized List<ResearchUpload> loadAll() {
        List<ResearchUpload> out = new ArrayList<ResearchUpload>();
        Cursor c = db().rawQuery("SELECT " + COLUMNS + " FROM " + CoreDatabase.RESEARCH + " ORDER BY seq", null);
        try {
            while (c.moveToNext()) {
                out.add(readEntry(c));
            }
        } finally {
            c.close();
        }
        return out;
    }

    @Override
    public ResearchUpload nextUnreported() {
        try (Cursor c = db().rawQuery("SELECT " + COLUMNS + " FROM " + CoreDatabase.RESEARCH
                + " WHERE session_id IS NOT NULL AND session_id <> '' AND report_finished_revision < status_revision"
                + " ORDER BY seq LIMIT 1", null)) {
            return c.moveToFirst() ? readEntry(c) : null;
        }
    }

    @Override
    public void finishReport(ResearchUpload entry, String rejection) {
        SQLiteStatement st = db().compileStatement("UPDATE " + CoreDatabase.RESEARCH
                + " SET report_finished_revision = ?, report_error = ?"
                + " WHERE measurement_id = ? AND client_upload_id = ? AND report_finished_revision < ?");
        try {
            st.bindLong(1, entry.getStatusRevision());
            bindNullable(st, 2, rejection);
            st.bindString(3, entry.getMeasurementId());
            st.bindString(4, entry.getClientUploadId());
            st.bindLong(5, entry.getStatusRevision());
            st.executeUpdateDelete();
        } finally {
            st.close();
        }
    }

    private static ResearchUpload readEntry(Cursor c) {
        return new ResearchUpload(c.getString(1), c.getString(0), c.getLong(2), nullableString(c, 3),
                c.getString(4), c.getString(5), c.getString(6), c.getLong(7), c.getLong(8),
                c.isNull(9) ? null : (int) c.getLong(9), c.getLong(10),
                ResearchUpload.State.valueOf(c.getString(11)), (int) c.getLong(12), c.getLong(13),
                c.isNull(14) ? null : c.getLong(14), nullableString(c, 15), nullableString(c, 16));
    }

    @Override
    public synchronized void insert(ResearchUpload e) {
        SQLiteStatement st = db().compileStatement("INSERT INTO " + CoreDatabase.RESEARCH + " (" + COLUMNS + ") "
                + "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)");
        try {
            st.bindString(1, e.getMeasurementId());
            st.bindString(2, e.getClientUploadId());
            st.bindLong(3, e.getSeq());
            bindNullable(st, 4, e.getSessionId());
            st.bindString(5, e.getSensor());
            st.bindString(6, e.getMac());
            st.bindString(7, e.getTemp());
            st.bindLong(8, e.getCo2());
            st.bindLong(9, e.getTimeUnix());
            bindNullable(st, 10, e.getRssi() == null ? null : Long.valueOf(e.getRssi()));
            st.bindLong(11, e.getMeasuredAtEpochMs());
            st.bindString(12, e.getState().name());
            st.bindLong(13, e.getFailedAttempts());
            st.bindLong(14, e.getStatusRevision());
            bindNullable(st, 15, e.getStatusAtEpochMs());
            bindNullable(st, 16, e.getRecordId());
            bindNullable(st, 17, e.getErrorDetail());
            st.executeInsert();
        } catch (SQLException ex) {
            throw new IllegalStateException("Research 항목 저장 실패(이미 있는 키일 수 있음): " + e.getMeasurementId(), ex);
        } finally {
            st.close();
        }
    }

    @Override
    public synchronized void update(ResearchUpload e) {
        int changed;
        // NULL은 = 로 비교되지 않으므로 IS를 쓴다(SQLite에서 IS는 NULL끼리도 같다고 본다).
        SQLiteStatement st = db().compileStatement("UPDATE " + CoreDatabase.RESEARCH
                + " SET state = ?, failed_attempts = ?, status_revision = ?, status_at_epoch_ms = ?, record_id = ?,"
                + " error_detail = ?"
                + " WHERE measurement_id = ? AND client_upload_id = ? AND seq = ? AND session_id IS ? AND sensor = ?"
                + " AND mac = ? AND temp = ? AND co2 = ? AND time_unix = ? AND rssi IS ? AND measured_at_epoch_ms = ?");
        try {
            st.bindString(1, e.getState().name());
            st.bindLong(2, e.getFailedAttempts());
            st.bindLong(3, e.getStatusRevision());
            bindNullable(st, 4, e.getStatusAtEpochMs());
            bindNullable(st, 5, e.getRecordId());
            bindNullable(st, 6, e.getErrorDetail());
            st.bindString(7, e.getMeasurementId());
            st.bindString(8, e.getClientUploadId());
            st.bindLong(9, e.getSeq());
            bindNullable(st, 10, e.getSessionId());
            st.bindString(11, e.getSensor());
            st.bindString(12, e.getMac());
            st.bindString(13, e.getTemp());
            st.bindLong(14, e.getCo2());
            st.bindLong(15, e.getTimeUnix());
            bindNullable(st, 16, e.getRssi() == null ? null : Long.valueOf(e.getRssi()));
            st.bindLong(17, e.getMeasuredAtEpochMs());
            changed = st.executeUpdateDelete();
        } catch (SQLException ex) {
            throw new IllegalStateException("Research 상태 저장 실패: " + e.getMeasurementId(), ex);
        } finally {
            st.close();
        }
        if (changed == 1) return;
        Cursor c = db().rawQuery("SELECT 1 FROM " + CoreDatabase.RESEARCH + " WHERE measurement_id = ?",
                new String[] {e.getMeasurementId()});
        boolean exists;
        try {
            exists = c.moveToNext();
        } finally {
            c.close();
        }
        throw new IllegalStateException((exists ? "요청 값과 식별 값은 바꾸지 않는다: " : "없는 키: ") + e.getMeasurementId());
    }

    private SQLiteDatabase db() {
        return database.getWritableDatabase();
    }

    private static void bindNullable(SQLiteStatement st, int index, String value) {
        if (value == null) st.bindNull(index);
        else st.bindString(index, value);
    }

    private static void bindNullable(SQLiteStatement st, int index, Long value) {
        if (value == null) st.bindNull(index);
        else st.bindLong(index, value);
    }

    private static String nullableString(Cursor c, int index) {
        return c.isNull(index) ? null : c.getString(index);
    }
}
