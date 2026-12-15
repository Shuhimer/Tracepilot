#### 패키지 저장소 설정

1. PyPI 또는 npm을 선택하고 해당 패키지 관리자에서 사용하지 않는 별칭을 입력하세요. 영문자나 숫자로 시작하고 영문자, 숫자, `.`, `_`, `-`만 사용해 64자 이내로 작성하세요.
2. 저장소 주소만 입력해도 됩니다. 설정을 직접 입력하거나 파일로 불러오려면 아래 예시를 참고하세요. 예시 주소를 실제 미러의 기본 주소로 바꾸세요. PyPI는 Simple API 경로(보통 `/simple/`)를 사용하세요.

HTTPS를 권장합니다. HTTP 다운로드는 암호화되지 않아 전송 중 변조될 수 있으므로 신뢰할 수 있는 내부 미러에서만 사용하세요.

**PyPI · HTTPS · `pip.conf`**

```ini
[global]
index-url = https://pypi.org/simple/
```

**PyPI · HTTP · `pip.conf`**

```ini
[global]
index-url = http://packages.internal:8081/pypi/simple/
trusted-host = packages.internal:8081
```

**npm · HTTPS · `.npmrc`**

```ini
registry=https://registry.npmjs.org/
strict-ssl=true
```

**npm · HTTP · `.npmrc`**

```ini
registry=http://packages.internal:8081/npm/
```

HTTP PyPI에서는 `trusted-host`에 인덱스 호스트만 적거나 일치하는 포트까지 적을 수 있습니다. 포트나 항목 전체를 생략해도 위 예시에서는 워커가 `packages.internal:8081`만 신뢰합니다. HTTPS에서는 `trusted-host`를 제외하세요.

#### 지원하는 설정

- 출력 가능한 ASCII 문자와 LF 또는 CRLF 줄바꿈으로 8 KiB 이내에 작성하세요. 키는 한 번씩만 쓰고 들여쓰기, 주석, 인증 정보, 토큰은 제외하세요. URL은 쿼리와 프래그먼트 없이 2,048자 이내로 입력하세요.
- `pip.conf`에는 `[global]`과 `index-url`이 필요합니다. `timeout`(1–600초), `retries`(0–10), `disable-pip-version-check`(`true` 또는 `false`)도 설정할 수 있습니다.
- `.npmrc`에는 `registry`가 필요합니다. `strict-ssl=true`, `audit`과 `fund`(`true` 또는 `false`), `fetch-timeout`(1–600000밀리초), `fetch-retries`(0–10)도 설정할 수 있습니다.

#### 연결 테스트, 저장 및 확인

1. `requests` 또는 `lodash`처럼 미러에 있는 패키지 이름만 입력하고 연결을 테스트하세요. 버전과 URL은 제외하세요. 기본 워커는 런타임 작업과 같은 설정을 사용하며 기본 패키지 ConfigMap과 공용 캐시는 사용하지 않습니다.
2. pip 또는 npm이 실제로 패키지를 설치하는 데 성공하면 **저장** 버튼이 활성화됩니다. 테스트를 시작한 시점부터 10분 안에 저장하세요. 입력값을 바꾸거나 결과가 만료되면 다시 테스트하세요.
3. 런타임 프로필의 PyPI 또는 npm 항목에서 별칭을 선택하세요. 프로필에서 추가하면 자동으로 선택됩니다. 프로필을 저장하고 **패키지 저장소 진단**에서 해당 프로필을 선택해 같은 패키지를 테스트하세요. 다른 패키지 입력란은 비워 두세요.

#### 단계별 오류 해결

- **대기 중 또는 런타임 환경** — 워커 가용 자원, 컨트롤러, Job, 워커 이미지와 테스트 제한 시간을 확인하세요.
- **패키지 메타데이터(HTTP GET)** — 404이면 기본 경로와 패키지 이름을, 401, 403 또는 407이면 게이트웨이 접근 권한을 확인하세요.
- **메타데이터 조회 시간 초과** — 소켓 시간 초과나 HTTP 408 또는 504는 경고입니다. 설치 결과를 기다리세요. pip 또는 npm은 남은 테스트 시간 안에서 설정한 제한 시간과 재시도 횟수를 적용합니다.
- **설치** — pip에는 워커의 Python 버전과 플랫폼에 맞는 wheel이 필요합니다. pip 등록 테스트에서는 의존 패키지 설치를 건너뜁니다. npm은 패키지 압축 파일과 의존 패키지를 확인하세요.
- **조회 또는 설치 중 네트워크 및 TLS 오류** — 워커의 DNS와 런타임 NetworkPolicy를 확인하세요. 저장소와 다운로드 서버의 실제 TCP 포트로 나가는 연결을 허용해야 합니다. 인증서의 호스트 이름과 인증서 체인을 확인하세요. 사설 CA는 운영자에게 런타임 CA 번들(`RUNTIME_CA_CONFIG_MAP`)에 추가하도록 요청하세요.
