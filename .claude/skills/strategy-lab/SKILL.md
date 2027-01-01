---
name: strategy-lab
description: 전략 연구소. 전략 아이디어를 퀀트팀이 코드와 백테스트로 만들고, 리스크팀이 심사한 뒤 회장 승인을 요청한다.
---
# 전략 연구소

아이디어: $ARGUMENTS

1. `quant` 에게 맡긴다: 전략 설계·구현(`trading/strategies/`), 테스트, `company/strategies/<이름>.md` 작성.
   - 바이낸스 접속이 막힌 환경이면 백테스트 숫자를 지어내지 말고 회장이 실행할 명령(`python -m trading backtest --top 30`, 전략 이름 바꾼 config)을 문서에 적게 한다.
2. 백테스트 결과가 있으면 `risk-manager` 에게 심사를 맡긴다. 없으면 회장에게 실행을 요청하고 결과를 받을 때까지 멈춘다.
3. 리스크 승인이 나면 회장에게 "config.yaml 전략 교체" 승인을 요청한다. 승인 전에는 config 를 바꾸지 않는다.
4. 보드 갱신, 커밋·푸시, 회장 보고(결과 숫자, 한계, 결정할 것).
