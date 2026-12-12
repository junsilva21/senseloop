package kr.ac.cbnu.senseloop.corebridge;

import android.content.Context;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;

/**
 * 관측 큐와 완료 근거를 단말에 영속 저장하는 SQLite 파일(senseloop_core.db) (F3 FR-63·FR-95).
 *
 * 무엇인지: 두 저장소(SqliteObservationQueueStore, SqliteCompletionEvidenceStore)가 같이 쓰는 데이터베이스다.
 * 왜 필요한지: 메모리 저장소는 앱 프로세스가 끝나면 비어서, 보내지 못한 관측과 동결한 완료 근거를 다시 보낼 수 없다.
 * 어떻게 동작하는지: 각 저장 메서드는 SQL 문 하나를 실행한다. SQLite는 문 하나를 자동 트랜잭션으로 커밋하므로,
 *   메서드가 돌아오면 앱 프로세스가 죽어도 다음 실행에서 같은 값을 읽을 수 있다(저장소 인터페이스의 규약 1).
 *   외부 라이브러리(Room 등)는 쓰지 않는다.
 *
 * 스키마 버전을 올릴 때는 onUpgrade에 이전 버전의 행을 보존하는 변환을 넣는다. 지우고 다시 만들면 보내지 못한 근거가 사라진다.
 */
public final class CoreDatabase extends SQLiteOpenHelper {
    static final String NAME = "senseloop_core.db";
    /** 1: 관측 큐·완료 근거. 2: Research 업로드 큐. 3: 단건 보고 결과 */
    static final int VERSION = 3;

    static final String OBSERVATIONS = "observation_queue";
    static final String COMPLETIONS = "completion_evidence";
    static final String RESEARCH = "research_upload";

    private static CoreDatabase instance;

    /** 앱 전체에서 하나만 쓴다. SQLiteOpenHelper는 스레드 안전하다. */
    public static synchronized CoreDatabase get(Context context) {
        if (instance == null) instance = new CoreDatabase(context.getApplicationContext());
        return instance;
    }

    CoreDatabase(Context context) {
        this(context, NAME);
    }

    /** 계측 시험이 앱의 실제 파일(senseloop_core.db)을 건드리지 않도록 다른 파일 이름으로 연다. */
    CoreDatabase(Context context, String name) {
        super(context, name, null, VERSION);
    }

    @Override
    public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE " + OBSERVATIONS + " ("
                + "session_id TEXT NOT NULL,"
                + "event_id TEXT NOT NULL,"
                + "seq INTEGER NOT NULL,"
                + "phase TEXT NOT NULL,"
                + "active_candidate INTEGER NOT NULL,"
                + "observed_at_epoch_ms INTEGER NOT NULL,"
                + "event_json TEXT NOT NULL,"
                + "state TEXT NOT NULL,"
                + "failed_attempts INTEGER NOT NULL,"
                + "server_status TEXT,"
                + "reason_code TEXT,"
                + "qualification TEXT,"
                + "PRIMARY KEY (session_id, event_id))");
        db.execSQL("CREATE TABLE " + COMPLETIONS + " ("
                + "session_id TEXT PRIMARY KEY NOT NULL,"
                + "state TEXT NOT NULL CHECK (state IN ('SEALED','FROZEN','LATE')),"
                + "sealed_json TEXT NOT NULL,"
                + "submission_json TEXT,"
                + "evidence_persisted_offset_ms INTEGER)");
        createResearch(db);
        addResearchReporting(db);
    }

    @Override
    public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        // 기존 테이블의 행은 그대로 두고, 없는 테이블만 만든다.
        if (oldVersion < 2) createResearch(db);
        if (oldVersion < 3) addResearchReporting(db);
    }

    private static void addResearchReporting(SQLiteDatabase db) {
        db.execSQL("ALTER TABLE " + RESEARCH + " ADD COLUMN report_finished_revision INTEGER NOT NULL DEFAULT -1");
        db.execSQL("ALTER TABLE " + RESEARCH + " ADD COLUMN report_error TEXT");
        db.execSQL("CREATE INDEX research_pending_reports ON " + RESEARCH + "(seq)"
                + " WHERE session_id IS NOT NULL AND session_id <> '' AND report_finished_revision < status_revision");
    }

    private static void createResearch(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE " + RESEARCH + " ("
                + "measurement_id TEXT PRIMARY KEY NOT NULL,"
                + "client_upload_id TEXT NOT NULL,"
                + "seq INTEGER NOT NULL,"
                + "session_id TEXT,"
                + "sensor TEXT NOT NULL,"
                + "mac TEXT NOT NULL,"
                + "temp TEXT NOT NULL,"
                + "co2 INTEGER NOT NULL,"
                + "time_unix INTEGER NOT NULL,"
                + "rssi INTEGER,"
                + "measured_at_epoch_ms INTEGER NOT NULL,"
                + "state TEXT NOT NULL,"
                + "failed_attempts INTEGER NOT NULL,"
                + "status_revision INTEGER NOT NULL,"
                + "status_at_epoch_ms INTEGER,"
                + "record_id TEXT,"
                + "error_detail TEXT)");
    }
}
