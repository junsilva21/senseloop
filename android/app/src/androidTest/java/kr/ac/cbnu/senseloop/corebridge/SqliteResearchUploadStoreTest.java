package kr.ac.cbnu.senseloop.corebridge;

import android.content.Context;

import androidx.test.ext.junit.runners.AndroidJUnit4;
import androidx.test.platform.app.InstrumentationRegistry;

import com.senseloop.core.research.ResearchUploadStore;
import com.senseloop.core.research.ResearchUploadStoreContract;

import org.junit.After;
import org.junit.runner.RunWith;

/**
 * SQLite 구현이 Research 업로드 저장소 규약(ResearchUploadStoreContract)을 지키는지 실기기에서 확인한다.
 *
 * 앱의 실제 파일(senseloop_core.db)은 건드리지 않는다. 시험마다 별도 파일을 지우고 새로 만든다.
 * reopen()은 앱 재실행처럼 연결을 닫고 같은 파일을 새 CoreDatabase로 다시 연다.
 */
@RunWith(AndroidJUnit4.class)
public class SqliteResearchUploadStoreTest extends ResearchUploadStoreContract {
    private static final String DB_NAME = "research_store_contract_test.db";

    private Context context;
    private CoreDatabase database;

    @Override
    protected ResearchUploadStore newStore() {
        context = InstrumentationRegistry.getInstrumentation().getTargetContext();
        context.deleteDatabase(DB_NAME);
        database = new CoreDatabase(context, DB_NAME);
        return new SqliteResearchUploadStore(database);
    }

    @Override
    protected ResearchUploadStore reopen() {
        database.close();
        database = new CoreDatabase(context, DB_NAME);
        return new SqliteResearchUploadStore(database);
    }

    @After
    public void deleteTestDatabase() {
        if (database != null) database.close();
        if (context != null) context.deleteDatabase(DB_NAME);
    }
}
