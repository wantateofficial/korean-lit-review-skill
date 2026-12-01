# 논문 선행연구용 스킬 (for Mac)

> 이 저장소는 **macOS용**입니다. Windows 사용자는 → [korean-lit-review-skill-windows (for Windows)](https://github.com/wantateofficial/korean-lit-review-skill-windows) 를 쓰세요. (Windows는 Python 설치가 필수입니다)

KCI · RISS · 해외 논문 통합 검색

Claude에게 **"○○ 선행연구 찾아서 정리해줘"** 한마디로 국내외 선행연구를 찾고 표로 정리하게 해 주는 도구입니다.
KCI(한국학술지인용색인), RISS(학위논문·국내학술논문), 해외 논문(OpenAlex·Crossref, 선택적으로 Google Scholar)을 한 번에 검색합니다.

- `korean-research.mcpb`: **Claude Desktop 확장 파일. 더블클릭하면 설치됩니다** (Claude에 내장된 Node.js로 실행, 따로 설치할 것 없음)
- `extension/`: 위 확장의 소스 (`manifest.json`, `server/index.js`)
- `research_mcp.py`: 같은 기능의 파이썬 버전 (Claude Code나 다른 MCP 클라이언트용, 표준 라이브러리만 사용)
- `skill/korean-lit-review/SKILL.md`, `korean-lit-review.zip`: 검색 → 고르기 → 참고문헌 따라가기 → 정리 순서를 Claude에게 알려 주는 스킬

---

## 왜 만들었나

논문을 쓸 때 선행연구 조사는 시간이 가장 많이 드는 일 중 하나입니다.

- KCI, RISS, Google Scholar를 **각각 따로** 들어가서 같은 검색어를 몇 번씩 바꿔 넣어야 합니다.
- 학위논문은 KCI에 없고, 학술지 논문의 피인용 정보는 RISS에 없어서 **한 곳만 봐서는 빠지는 연구**가 생깁니다.
- 찾은 논문을 엑셀에 옮기고, 참고문헌을 따라가며 또 찾는 일이 반복됩니다.

이 도구는 그 반복 작업을 Claude에게 맡기기 위해 만들었습니다. 연구자는 주제와 기간만 말하고, **어떤 논문을 읽을지 판단하는 일**에 시간을 쓰면 됩니다.

## 무엇을 할 수 있나

| 단계 | Claude가 하는 일 |
|---|---|
| 1. 검색어 넓히기 | 동의어·관련어·영어 검색어를 만듦 (예: 신어 → 신조어, 새말, Korean neologism) |
| 2. 통합 검색 | KCI + RISS(학위·국내학술) + 해외 논문을 한 번에 검색하고 중복을 합침 |
| 3. 고르기 | 초록·대상·방법·피인용 수를 보고 관련도 순으로 추림 |
| 4. 거슬러 올라가기 | 핵심 KCI 논문의 키워드와 참고문헌을 보고 놓친 연구를 더 찾음 |
| 5. 정리 | 선행연구 표, 연구 흐름, 연구 공백, 먼저 읽을 논문 5편 |

### 들어 있는 도구 (MCP)

| 도구 | 하는 일 |
|---|---|
| `search_all` | KCI + RISS + 해외 논문 통합 검색, 제목 기준 중복 제거 |
| `kci_search` | KCI 논문 검색 (초록, KCI 피인용 수, 학술지, 링크) |
| `kci_article_detail` | KCI 논문 상세: 전체 초록, 키워드, 참고문헌 목록 |
| `riss_search` | RISS 학위논문(석·박사)·국내학술논문 검색 |
| `scholar_search` | 해외 논문 검색 (OpenAlex → 막히면 Crossref, SerpAPI 키가 있으면 Google Scholar) |

### 할 수 없는 것

- 논문 **원문(PDF)** 은 가져오지 않습니다. 서지 정보와 초록까지만 가져오고, 원문은 KCI·RISS에서 직접 받아야 합니다.
- Google Scholar는 자동 검색을 허용하지 않아서 기본으로는 쓰지 않습니다. 대신 OpenAlex(무료, 약 2억 5천만 편)에서 찾고, OpenAlex 무료 사용량이 다 차면 Crossref로 대체하며, Google Scholar 검색 링크를 함께 줍니다.
- RISS 논문은 피인용 수가 나오지 않습니다.

---

## 쓰려면 해야 할 일

### 1. KCI Open API 키 받기 (필수, 무료)

1. [KCI](https://www.kci.go.kr) 로그인 (KCI 개인회원은 한국연구재단 KRI 회원가입으로 만듭니다)
2. KCI 데이터 제공 → OPEN API → **OPEN API 키신청**
3. 이용 목적·기간·**신청 IP**(지금 쓰는 인터넷의 공인 IP)를 적어 제출
4. 담당자 승인 후(보통 1주일 안) 이메일로 키가 옵니다

> 개인 연구용은 이 온라인 신청으로 충분합니다. 기관 명의로 쓰려면 공문이 따로 필요합니다.
> 키는 신청한 IP에서만 작동할 수 있습니다. 다른 네트워크에서 쓰려면 KCI 마이페이지에서 IP를 추가하세요.

RISS와 해외 검색(OpenAlex)은 **키 없이** 작동합니다.

### 2. Claude Desktop에 설치 (가장 쉬운 방법)

1. 이 저장소에서 [`korean-research.mcpb`](korean-research.mcpb)를 내려받습니다 (파일 클릭 → 오른쪽 위 다운로드 버튼).
2. 내려받은 파일을 **더블클릭** → Claude Desktop에 설치 창이 뜨면 **Install(설치)**.
3. 설정 칸에 **KCI API 키**를 넣고 저장합니다. (SerpAPI 키, OpenAlex 이메일은 비워 둬도 됩니다)
4. 새 대화를 열고 도구 목록에 `korean-research`가 보이면 끝입니다.

> 더블클릭이 안 되면: Claude Desktop → 설정 → Extensions(확장) → Advanced settings → **Install Extension…** 에서 파일을 고르세요.

### 3. (다른 방법) 직접 설정 파일로 연결

먼저 내려받기:
```bash
git clone https://github.com/wantateofficial/korean-lit-review-skill.git ~/Documents/korean-lit-review-skill
```

**Claude Desktop 설정 파일로 연결** (Node.js가 설치돼 있을 때): 설정 → 개발자 → Edit Config에 추가
```json
{
  "mcpServers": {
    "korean-research": {
      "command": "node",
      "args": ["/Users/내맥아이디/Documents/korean-lit-review-skill/extension/server/index.js"],
      "env": { "KCI_API_KEY": "발급받은키" }
    }
  }
}
```

### 4. Claude Code(터미널)에 연결

```bash
# Node.js 버전
claude mcp add korean-research -s user -e KCI_API_KEY=발급받은키 -- node ~/Documents/korean-lit-review-skill/extension/server/index.js
# 또는 파이썬 버전
claude mcp add korean-research -s user -e KCI_API_KEY=발급받은키 -- python3 ~/Documents/korean-lit-review-skill/research_mcp.py
```

터미널에서 바로 테스트:
```bash
KCI_API_KEY=발급받은키 node ~/Documents/korean-lit-review-skill/extension/server/index.js --test "신어 형성" "Korean neologism"
```
KCI·RISS·OpenAlex 결과가 함께 나오면 정상입니다. (RISS 규칙 때문에 10~20초쯤 걸립니다)

### 5. 스킬 넣기

- **Claude Desktop / claude.ai**: 설정 → Capabilities(기능) → Skills → 업로드에서 `korean-lit-review.zip` 올리기
- **Claude Code**:
  ```bash
  mkdir -p ~/.claude/skills && cp -R ~/Documents/korean-lit-review-skill/skill/korean-lit-review ~/.claude/skills/
  ```

### 6. 써 보기

> 신어 형성에 관한 선행연구를 2010년 이후로 찾아서 표로 정리하고, 연구 공백도 짚어줘

---

## 선택 설정 (환경 변수)

| 이름 | 필수 | 설명 |
|---|---|---|
| `KCI_API_KEY` | 필수 | KCI Open API 인증키 |
| `SERPAPI_KEY` | 선택 | 넣으면 해외 검색에 Google Scholar 결과를 씀 (무료 한도를 넘으면 유료) |
| `OPENALEX_API_KEY` | 선택 | OpenAlex 무료 키. 키 없이는 같은 인터넷을 쓰는 사람들과 하루 무료 사용량을 나눠 써서 금방 막힐 수 있습니다 (막히면 Crossref로 대체) |
| `OPENALEX_MAILTO` | 선택 | OpenAlex에 알릴 연락 이메일 |
| `RISS_MIN_INTERVAL` | 선택 | RISS 요청 간격(초). 기본 10 (riss.kr robots.txt의 Crawl-delay) |

## 왜 검색이 10~20초 걸리나요?

RISS가 robots.txt로 **요청 사이 10초 간격**(Crawl-delay 10)을 요구해서, 학위논문과 국내학술논문을 차례로 가져오는 데 최소 10초가 걸립니다. KCI와 해외 검색은 그동안 동시에 진행됩니다. RISS 서버에 부담을 주지 않기 위한 것이니 간격을 줄이지 않는 것을 권합니다.

## 꼭 지켜 주세요

- **키를 GitHub에 올리지 마세요.** KCI 키는 개인별·IP별로 발급됩니다. 설정 파일이나 `.env`에만 두세요.
- **검색 결과 데이터를 다시 배포하지 마세요.** KCI 이용 조건상 받은 원천 데이터를 제3자에게 넘기거나 재배포할 수 없습니다. 이 저장소에는 코드만 있습니다.
- **출처를 밝혀 주세요.** KCI 데이터를 쓴 결과물(논문, AI 모델, 서비스)에는 "KCI(한국학술지인용색인) 데이터 활용"을 명시해야 합니다.
- **RISS에 무리를 주지 마세요.** RISS 공식 API는 기관·대학에만 발급되므로, 이 도구는 누구나 볼 수 있는 RISS 검색 화면을 읽습니다. 기본 10초 간격을 줄이지 않는 것을 권합니다. RISS 화면 구조가 바뀌면 검색 부분을 고쳐야 할 수 있습니다.
- 도구가 돌려준 서지 정보는 반드시 원문과 대조해 확인한 뒤 인용하세요.

## 라이선스

코드는 [MIT License](LICENSE)입니다. 검색으로 가져온 데이터의 권리와 이용 조건은 각 제공처(KCI·RISS·OpenAlex·Google Scholar)를 따릅니다.
