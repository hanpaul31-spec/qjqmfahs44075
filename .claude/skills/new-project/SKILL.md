---
name: new-project
description: 새 영상 제작 의뢰를 접수하고 프로젝트 폴더를 만든다. 회장이 새 영상을 만들어 달라고 하거나 company/inbox/ 에 새 의뢰서가 있을 때 사용.
argument-hint: <의뢰 내용 또는 inbox 파일 경로>
---

# 새 프로젝트 접수

의뢰 내용: $ARGUMENTS

1. `date +%Y%m%d` 로 오늘 날짜를 확인하고 프로젝트 ID `P-YYYYMMDD-<짧은영문슬러그>` 를 정한다.
2. `company/projects/<ID>/` 폴더를 만든다.
3. `templates/00_의뢰서.md` 형식으로 `00_의뢰서.md` 를 작성한다.
   - 의뢰 내용이 inbox 파일이면 그 내용을 옮기고, 원본은 `company/inbox/처리완료/` 로 옮긴다.
   - 빠진 항목(플랫폼, 길이, 타깃, 목적)은 `company/회사소개.md` 의 기본값을 쓰고 "기본값 적용"이라고 표시한다.
4. `status.md` 를 만든다:
   ```
   # <ID> 상태
   현재 단계: 기획
   담당: 기획팀
   반려 횟수: 기획 0 / 대본 0 / 콘티·아트 0 / 편집·마케팅 0
   ## 이력
   - YYYY-MM-DD 접수
   ```
5. `python3 scripts/log_event.py project_new --project <ID> --title "<제목>"` 으로 기록한다.
6. `pm` 에이전트에게 `company/board.md` 의 📥 접수 칸에 추가하라고 맡긴다.
7. 회장에게 프로젝트 ID와 의뢰 요약, 가정한 기본값을 보고하고
   "바로 제작을 시작하려면 `/produce <ID>`" 라고 안내한다.
