# Blender Substance Tools 베이크와 SPP 확인

## SPP가 필요한 제작 작업

Blender의 기존 Substance Tools에서 시작한다. 해당 프로젝트의 `painter:main` 단독 heavy 단계를 시작한 다음 실제 단계 ID를 넘긴다. 기존 프로젝트는 UPDATE와 베이크 선택을 유지한다. CREATE는 새 프로젝트에만 쓴다. 아래 두 예시는 서로 다른 작업이며 한 번에 한 요청만 보낸다.

```python
from substance_tools import api

# 새 프로젝트
result = api.dispatch_painter_request(workstation_phase_id=phase_id, action="CREATE", bake_backend="AUTO")
# 기존 프로젝트에서 한 세트를 명시적으로 CLI로 계산할 때
# result = api.dispatch_painter_bake(workstation_phase_id=phase_id, texture_sets=["Stone"], bake_backend="CLI")
```

| 요청 | 처리 |
| --- | --- |
| `AUTO` | 기본값. 이전에 명시적으로 선택한 CLI 맵의 입력·설정·세트·리소스 버전이 일치하는 UPDATE에서만 기존 투영까지 그대로 재사용한다. 새 계산은 Painter에서 실행한다. |
| `PAINTER` | Painter 내부 베이커를 사용한다. |
| `CLI` | Designer의 `substance3d_baker.exe`로 활성 맵을 계산한다. Painter에서 해당 세트에 할당하고 읽어 본 뒤 같은 프로젝트를 저장한다. |

독립 베이커는 Painter의 자동 케이지 모양을 가져오지 못한다. 명시적 `CLI`를 고르면 앞뒤 거리가 바운딩 박스 기준 각각 0.01인 투영을 쓴다. 파일 케이지가 있으면 해당 세트의 파일을 쓴다. 이후 `AUTO`가 맵을 재사용할 때도 이 투영을 유지한다. Painter의 자동 케이지로 다시 계산하려면 `PAINTER`를 지정한다. 내부 베이크가 성공하면 기존 CLI 재사용 기록을 해제한다.

단일 세트의 High 파일이 여러 개이거나 내장 소스 보존, 엄격한 소스 패키지, 수동 시작, ID 마스크 이관은 내부 베이커가 처리한다. 강제로 CLI를 요청한 경우 지원하지 않는 조합은 실패로 알린다. 대기열 단계가 없는 기존 수동 버튼은 Painter에서 처리한다.

Painter가 실제 활성화한 맵만 계산한다. 원본 노멀과 기존 ID 마스크 때문에 생략한 맵은 건드리지 않는다. 임시 PNG는 일괄 검증 후 프로젝트에 넣는다. 이미 연동된 Painter heavy 단계 안에서 처리하므로 별도로 독립 베이커 차례를 신청하지 않는다. 최초 설치 환경에서 `uv run painter_offline.py --help`로 의존성을 준비한다. 연동 시에는 오프라인으로 실행한다.

```powershell
Set-Location "$HOME\Documents\GitHub\substance-tools"
uv run painter_offline.py verify-bake '.\texture\Stone_SP.spp' --request-id 1234567890 --action UPDATE
```

완료 판정에는 같은 request_id·action·spp의 `SUCCESS`와 `native_completion_kind=saved`가 필요하다. `verify-bake`는 같은 폴더의 마지막 요청과 SPP를 대조한다. 다른 프로젝트의 기록이면 중단한다. `backend`는 `CLI`, `CLI_REUSE`, `PAINTER` 중 하나이고, 과거에 항목을 기록하지 않았으면 `unknown`이다. CLI 출력은 파일에 내장된 리소스 이름·크기도 검증한다. 실제 할당은 Painter가 저장 전후에 확인한다. `accepted_to_save_ms`는 Painter가 요청을 수락해 저장할 때까지이며 대기열·앱 실행 시간은 포함하지 않는다.

자동화에서는 전송 직후 확보한 요청 ID와 작업 종류를 `--request-id`와 `--action`에 전달한다. 프로젝트가 같아도 마지막 저장이 다른 요청이면 종료 코드 1을 반환한다. 옵션 생략 시 해당 프로젝트의 마지막 기록을 조회한다.

### 측정 결과

2026-12-15에 Blender 5.2.2와 Painter 12.1.5에서 두 세트·1024px·X2·총 14맵을 같은 시험 SPP로 UPDATE했다. Painter 수락부터 저장까지 내부 베이크는 17.24초, 새 CLI 계산은 29.58초와 33.17초였다. 다음 Blender 실행에서 동일 입력을 다시 전송하자 AUTO가 이미 저장된 CLI 맵을 확인해 0.54초에 프로젝트를 저장했다. 재개방 후 14개 슬롯·버전과 노멀 및 ID 표본을 대조했다.

새 계산만 필요한 경우에는 기본값을 권장한다. 반복 처리에서 절약한 시간에는 대기열과 Blender 전송 시간이 포함되지 않는다. 자동 케이지와 CLI 고정 거리 투영의 차이가 있으므로 이 결과로 다른 제작물의 소요 시간이나 픽셀 일치를 보장할 수 없다. 시험 방법은 `tests/blender_cli_maps_smoke.py`와 `tests/verify_cli_fixture.py`에 있다.

## Painter를 열지 않고 파일만 검사하거나 출력하기

PowerShell에서 이 저장소의 `painter_offline.py`를 `uv run`으로 실행한다. 별도 Python 3.10 환경에 필요한 패키지를 uv가 준비한다. Blender와 Painter의 Python이나 현재 열린 프로젝트는 변경하지 않는다. 아래 예시는 설치된 Adobe 샘플과 새 임시 출력 경로를 쓴다.

```powershell
Set-Location "$HOME\Documents\GitHub\substance-tools"
$spp = "$env:ProgramFiles\Adobe\Adobe Substance 3D Painter\resources\samples\JadeToad.spp"
$result = uv run painter_offline.py list $spp | ConvertFrom-Json
$result.items | Format-Table key, width, height, format
$out = Join-Path $env:TEMP ("Toad-" + [guid]::NewGuid())
uv run painter_offline.py extract $spp --item cache/Toad/BaseColor --item 'image/Opacity Mask from Mesh Toad' --out $out
```

## 어떤 명령을 쓸지 고르기

| 필요한 결과 | 명령 | 제한 |
| --- | --- | --- |
| 저장된 채널, 이미지, 내장 파일 목록 | `list` | 파일에 저장된 항목만 읽는다. |
| 저장 당시 채널 캐시 | `extract --item cache/세트명/BaseColor` | 작업 해상도와 저장 시점 기준이다. Normal은 높이와 합성한 DirectX 출력과 다를 수 있다. |
| 베이크 맵, 원본 이미지, 이미지로 저장된 마스크 | `extract --item 'image/목록의 이름'` | 생성기나 브러시로 만든 마스크를 새로 계산할 수 없다. |
| 내장 메시와 그래프 | `extract --item file/scene.assbin` 또는 목록의 `file/…sbsar` | 프로젝트에 내장된 형식을 유지한다. 원본 FBX 복원 기능은 없다. |
| 기존 최종 PNG | `final` | 이전에 출력한 PNG가 있어야 한다. 새 프리셋 적용과 해상도 변경에는 Painter가 필요하다. |
| High/Low 메시에서 새 맵 만들기 | `bake` | 설치된 Designer의 독립 베이커와 공용 고부하 작업 자리가 필요하다. SPP에 임포트하지 않는다. |

모든 출력 명령에서 `--dry-run`으로 대상을 확인할 수 있다. 실제 출력은 새 디렉터리에만 만든다. 각 명령은 완료 시 JSON을 표준 출력에 쓰고 각 출력 폴더의 `manifest.json`에 파일별 크기와 SHA-256을 기록한다. 종료 코드 0은 성공, 1은 입력·실행 문제, 2는 인수 오류다. 진단은 표준 오류에 기록한다. 재실행은 기존 폴더를 덮어쓰지 않는다. 먼저 해당 폴더의 기록을 확인한다.

## 저장된 채널과 이미지

이 판독기는 Painter 12.1.5에서 확인한 HDF5 구조를 사용한다. Adobe의 공개 파일 형식 계약은 없다. 신뢰하는 로컬 프로젝트에서 사용한다. 열린 앱의 미저장 편집은 반영되지 않는다. 캐시가 비었거나 해당 형식을 지원하지 않으면 다른 파일을 대신 사용하지 않는다.

- `cache/`는 캐시된 원래 방향을 상하 반전해 저장한다. 확인한 슬롯은 BaseColor, Height, Roughness, Metallic, Normal로 표시하며 나머지는 슬롯 번호를 유지한다. 스칼라 채널은 첫 성분을 쓴다. 여러 캐시는 내부 ID로 구분한다.
- `image/`는 리소스 색인 이름으로 선택한다. 여러 타일은 `@u,v`로 구분한다. 색인에 없는 리소스는 해시 이름과 `indexed=false`로 구분한다. 과거 데이터나 라이브러리 리소스일 수 있다.
- 정수 데이터는 PNG, 실수 데이터는 TIFF로 쓴다. 저장된 픽셀을 복원하며 색상 관리나 프리셋 변환은 하지 않는다. ICC 프로필은 복사하지 않는다. `icc_bytes`로 존재를 확인한다. 입력 파일과 동일한 인코딩이나 파일 바이트를 보장하지 않는다.

## 기존 최종 텍스처 재사용

```powershell
$spp = '.\texture\Wood_SP.spp'
$out = Join-Path $env:TEMP ("Wood-" + [guid]::NewGuid())
uv run painter_offline.py final $spp --set Wood --out $out --dry-run
```

기본 대상은 Color, Normal, Extra다. 필요한 역할만 `--role Color --role Normal`처럼 지정할 수 있다. 최종 파일을 복사할 때는 `--dry-run`을 뺀다.

Substance Tools의 Painter 시작 플러그인이 새 코드를 로드한 이후 정상 출력하면 `%LOCALAPPDATA%\SubstanceTools\offline`에 프로젝트별 마지막 출력 기록 하나가 남는다. 기존 원본과 요청 ID, 작업 대기열, Blender의 적용 절차는 유지한다. 알파 비교나 미저장 편집이 남은 출력은 등록하지 않는다. 기존 세션에는 플러그인 재로드 또는 다음 정상 시작 때 반영된다.

- 기본 모드에서 SPP의 경로·크기·수정 시각·파일 ID를 비교한다. 과거 기록에 SPP의 SHA-256이 있으면 전체 해시도 대조한다. PNG는 기록된 요청의 세트명과 SHA-256을 대조한다. Blender가 이름을 바꾼 뒤의 `T_` 파일도 확인한다. 외부 라이브러리 변경은 확인하지 않는다.
- 기록이 전혀 없는 과거 출력만 `--existing`으로 읽을 수 있다. 이 경우 캐시의 세트명, PNG 이름·크기·수정 시각을 검사해도 동일한 Painter 요청에서 왔다는 근거가 없으므로 `unverified_existing_png`로 구분한다. 존재하는 기록이 불일치하면 이 옵션으로도 우회할 수 없다.

## 독립 베이크

```powershell
$out = Join-Path $env:TEMP ("Baked-" + [guid]::NewGuid())
$spp = '.\texture\Stone_SP.spp'
uv run painter_offline.py bake --spp $spp --map normal --map ao --out $out --dry-run
```

`--spp`는 같은 경로의 `.substance_tools_request.json`에서 해당 SPP의 완료된 요청을 찾는다. 여러 세트라면 `--set Stone`처럼 정확한 세트명을 지정한다. Adobe `info`의 Material ID와 UV 0의 1001 타일을 대조해 해당 Low 메시만 선택한다. Low·High 파일, 케이지 경로, 크기, 안티앨리어싱, 이름 매칭과 AO 옵션을 읽는다. 요청을 다시 전송하거나 수정하지 않는다. 메시 파일은 현재 디스크 버전을 읽는다. 다른 프로젝트의 전송 기록이면 중단한다. 명시 입력은 아래처럼 사용한다.

```powershell
uv run painter_offline.py bake --low .\low.obj --high .\high.obj --map normal --map ao --size 2048 --out $out --dry-run
```

High 파일은 `--high`를 반복하거나 `--low-as-high`로 Low를 사용할 수 있다. 기본 맵은 DirectX 노멀이다. `--mesh`에는 Adobe 베이커의 `info`에서 얻은 전체 Low 메시 경로를 쓴다. 선택하지 않으면 Low 전체를 처리한다. 기존 마스크, Painter 레이어, 기존 ID를 새 베이크에 합성하지 않는다. Painter 자동 케이지나 설정과의 완전 일치는 보장하지 않는다.

실제 베이크는 공유 대기열에서 별도 자원 `substance3d_baker:cli`, 범위 `exclusive=["editor"]`, 부하 `heavy`로 단계를 시작한다. `started=true` 확인 뒤 `--dry-run`을 `--phase <활성 단계 ID>`로 바꾼다. 명령은 공용 고부하 자리와 단계 소유권을 확인하며 임의로 대기열을 열거나 끝내지 않는다. 종료 결과 및 실제 프로세스 종료 확인 후 호출자가 반납한다. Painter를 조작하는 후속 단계에는 기존 `painter:main` 절차를 쓴다.

## 검증

2026-12-14에 Designer 16.1.0의 독립 CPU 베이커로 128×128 PNG 10종을 출력해 모두 디코딩했다. 평평한 Low 위에 높이 0.15인 High를 투영했을 때 좌우 단면 노멀의 X 값은 −0.287과 +0.287로 설계한 경사와 일치했다. 이 시험은 단일 High OBJ를 사용했다. 여러 High FBX의 결합과 Painter 프리셋의 픽셀 일치는 별도 확인이 필요하다.

- `uv run tests/offline_bake_smoke.py --dry-run`은 임시 메시 두 개로 계획을 만든다. 실제 시험은 고부하 단계에서 `uv run tests/offline_bake_smoke.py --phase <활성 단계 ID>`로 실행한다. 128픽셀 맵 10종의 출력 형식, 노멀의 공간 변화를 확인하고 임시 폴더를 정리한다.
- `uv run --python 3.10 --with h5py --with numpy --with lz4 --with imagecodecs --with tifffile python -B -m unittest discover -s tests`로 단위 검사를 실행한다. Painter API 연결은 대역을 사용한다.

Adobe의 [명령줄 옵션](https://experienceleague.adobe.com/en/docs/substance-3d-painter/using/pipeline-and-integration/configuration/command-lines), [원격 제어](https://experienceleague.adobe.com/en/docs/substance-3d-dev/painter-python/tutorials/remote-control), [내보내기 API](https://experienceleague.adobe.com/en/docs/substance-3d-dev/painter-python/api/substancepainter-package/export)를 참고했다.
