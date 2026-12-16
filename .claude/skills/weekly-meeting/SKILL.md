---
name: weekly-meeting
description: 주간 전체 회의. 한 주 실적 회고, 반려 사유 분석으로 교훈 정리(company/memory/교훈.md 갱신), 다음 주 기획 아이디어 회의를 한다. 매주 정기 실행용.
---

# 주간 전체 회의

## 1. 자료 수집
- `date +%F` 로 날짜 확인.
- 최근 7일의 `company/meetings/*-daily.md`, 모든 프로젝트의 `status.md` 와 `07_검수.md` 를 읽는다.

`python3 scripts/log_event.py meeting_start --kind weekly --text "주간 회고와 아이디어 회의"` 로 기록한다.
각 부서 회고·아이디어는 `log_event.py report` 또는 `idea` 로 기록하고, 끝나면 `meeting_end` 를 기록한다.

## 2. 실적 보고
`pm` 에게 집계를 맡긴다: 이번 주 접수/완료/진행중/막힘 프로젝트 수, 단계별 반려 횟수, 평균 QA 점수.

## 3. 회고 (병렬)
`qa-reviewer` 와 각 제작 부서(planner, writer, director, art-director, editor, marketer)에게
**한 메시지에서 병렬로** 묻는다 (파일 수정 금지):
"이번 주 우리 부서가 잘한 점 1개, 반려·문제의 원인 1개, 다음 주 개선 약속 1개를 보고하라."

## 4. 교훈 정리
보고 내용 중 반복되는 문제를 골라 `company/memory/교훈.md` 에 추가한다.
- 형식: `- [부서] 교훈 내용 (출처: YYYY-MM-DD 주간회의)`
- 이미 있는 교훈과 겹치면 합친다. 전체 30줄을 넘으면 오래되고 덜 중요한 것을 정리한다.
- 모든 직원이 작업 전 이 파일을 읽으므로, 회사가 매주 똑똑해지는 장치다.

## 5. 다음 주 아이디어 회의
- `planner` 와 `marketer` 에게 병렬로 다음 주 콘텐츠 아이디어 각 3개씩을 요청한다.
- 대표가 6개 중 상위 3개를 골라 이유와 함께 정리한다.
- 결과를 `company/inbox/아이디어_YYYY-MM-DD.md` 에 저장한다 (회장 승인 후 접수).

## 6. 회의록과 마무리
- `pm` 이 `company/meetings/YYYY-MM-DD-weekly.md` 를 작성한다.
- `python3 scripts/build_office.py` 로 가상 오피스 갱신.
- git 커밋 후 푸시. 커밋 메시지: `회의: YYYY-MM-DD 주간 회의`
- 회장에게 보고: 주간 실적 3줄, 새 교훈, 추천 아이디어 3개, 결재 필요 사항.
