package kr.ac.cbnu.senseloop.corebridge;

import android.content.Context;
import android.content.SharedPreferences;

import com.senseloop.core.integration.KeyValueStore;

/**
 * Core 연동 상태(결과를 모르는 시작 요청, 미확인 원세션 ID)를 SharedPreferences에 저장한다.
 * commit()을 써서 메서드가 돌아오기 전에 파일에 쓴다. 실패하면 예외를 던진다(KeyValueStore 규약).
 * 토큰·Research 키 같은 비밀 값은 여기에 넣지 않는다.
 */
final class PrefsKeyValueStore implements KeyValueStore {
    private final SharedPreferences prefs;

    PrefsKeyValueStore(Context context) {
        this.prefs = context.getApplicationContext().getSharedPreferences("senseloop_core", Context.MODE_PRIVATE);
    }

    @Override public String get(String key) { return prefs.getString(key, null); }

    @Override public void put(String key, String value) {
        if (!prefs.edit().putString(key, value).commit()) throw new IllegalStateException("저장 실패: " + key);
    }

    @Override public void remove(String key) {
        if (!prefs.edit().remove(key).commit()) throw new IllegalStateException("삭제 실패: " + key);
    }
}
