# 클로드 트레이딩

바이낸스 USDⓈ-M 선물(코인 + 주식 토큰 전 종목) 자동매매 시스템과, 그것을 운영하는 AI 직원 회사.

> ⚠️ 선물 거래는 원금 이상의 손실이 날 수 있습니다(레버리지). 이 프로그램은 수익을 보장하지 않습니다.

## 설치 (회장 PC 또는 서버)
```bash
git clone <이 저장소> && cd qjqmfahs44075
python3 -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env     # 파일을 열어 API 키 입력
python3 -m pytest -q     # 테스트 통과 확인
```

## 바이낸스 API 키 만들기
1. 바이낸스 → API 관리 → API 만들기
2. 권한: **Enable Futures** 켜기, **Enable Withdrawals(출금)는 끄기**
3. **IP 접근 제한** 켜고 이 프로그램을 돌릴 PC·서버의 IP만 등록
4. 선물 지갑에 운용할 금액만 넣기

## 사용 순서
| 순서 | 명령 | 하는 일 |
|---|---|---|
| 1 | `python -m trading universe` | 거래 대상 종목 목록 (키 불필요) |
| 2 | `python -m trading backtest --top 30` | 상위 30종목 백테스트 (키 불필요) |
| 2-1 | `python -m trading portfolio --source archive --profiles all` | 한 계좌(10,000 USDT) 포트폴리오 백테스트 — 동시 포지션·증거금·하루 손실·낙폭 중단·복리·펀딩비 반영, 위험 프로필(`config/risk_profiles.yaml`) 비교 (키 불필요) |
| 3 | `python -m trading check` | 키·잔고 확인 |
| 4 | `python -m trading scan` | 지금 낼 주문 계획만 보기 (주문 안 냄) |
| 5 | `python -m trading run --live --loop` | 실전 자동매매 (4시간 봉마다) |
| - | `python -m trading status` | 자산·포지션·위험 상태 |
| - | `python -m trading kill` | **비상 정지**: 주문 취소 + 전 포지션 청산 + 신규 진입 중단 |
| - | `python -m trading resume` | 최대 낙폭 중단 해제 (회장 판단) |

`STOP` 파일을 저장소 폴더에 만들면 신규 진입만 멈춥니다(기존 포지션과 손절은 유지). 지우면 재개합니다.

## 안전장치 (config/config.yaml)
- 거래당 위험 자산의 0.5%, 레버리지 최대 3배, 동시 포지션 3개, 증거금 사용 50% 이하
- 하루 손실 3% → 그날 신규 진입 중단 / 최고점 대비 15% 손실 → 전면 중단
- 모든 진입에 거래소 손절 예약, 실패 시 즉시 청산
- 격리 마진, 거래대금 2천만 달러 미만 종목 제외
