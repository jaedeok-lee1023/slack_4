import os
import sys
import io
import datetime
from pathlib import Path
from dotenv import load_dotenv
from PIL import Image
from playwright.sync_api import sync_playwright
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from kurly import clusters

# 🎯 2026년 한국 공휴일 목록 (YYYY-MM-DD 형식)
HOLIDAYS = {
    "2026-01-01",  # 신정
    "2026-02-16",  # 설날 연휴
    "2026-02-17",  # 설날
    "2026-02-18",  # 설날 연휴
    "2026-03-01",  # 삼일절
    "2026-03-02",  # 대체공휴일(삼일절)
    "2026-05-05",  # 어린이날
    "2026-05-24",  # 부처님오신날
    "2026-05-25",  # 대체공휴일(부처님오신날)
    "2026-06-03",  # 전국동시지방선거
    "2026-06-06",  # 현충일
    "2026-08-15",  # 광복절
    "2026-08-17",  # 대체공휴일(광복절)
    "2026-09-24",  # 추석 연휴
    "2026-09-25",  # 추석
    "2026-09-26",  # 추석 연휴
    "2026-10-03",  # 개천절
    "2026-10-05",  # 대체공휴일(개천절)
    "2026-10-09",  # 한글날
    "2026-12-25",  # 크리스마스
}

# 📆 오늘 날짜 가져오기
today = datetime.date.today().strftime("%Y-%m-%d")

# 🚫 오늘이 공휴일이면 실행하지 않고 종료
if today in HOLIDAYS:
    print(f"📢 오늘({today})은 공휴일이므로 실행하지 않습니다.")
    sys.exit(0)

# 환경 변수에서 Slack 토큰 로드
load_dotenv()
SLACK_TOKEN = os.environ.get("SLACK_TOKEN")

# 파일 경로 설정
BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "전기차 충전구역 이용 안내.html"
GIF_PATH = BASE_DIR / "ev_charging_guide_preview.gif"


def generate_autoplay_gif(html_path: Path, gif_path: Path, scene_hold_sec: float = 2.4, fps: int = 10) -> Path:
    """
    HTML의 5개 3D 모션그래픽 씬을 렌더링하여 슬랙 인라인 자동재생용 GIF로 생성합니다.
    - 상/하단 컨트롤 버튼을 숨기고 깔끔한 DID 전광판 화면만 캡처합니다.
    - 슬랙 인라인 자동재생 용량 제한을 넘지 않도록 최적 해상도(720x405) 및 팔레트 양자화를 적용합니다.
    """
    if gif_path.exists():
        print(f"✅ 기존 미리보기 GIF를 사용합니다: {gif_path.name}")
        return gif_path

    if not html_path.exists():
        raise FileNotFoundError(f"HTML 파일을 찾을 수 없습니다: {html_path}")

    print("🎬 HTML 3D 모션그래픽을 슬랙 자동재생용 GIF로 변환 중입니다...")
    frames = []
    frames_per_scene = int(scene_hold_sec * fps)
    frame_interval_ms = int(1000 / fps)

    with sync_playwright() as p:
        # Headless 환경에서도 Three.js WebGL이 정상 렌더링되도록 SwiftShader 활성화
        browser = p.chromium.launch(
            headless=True,
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"]
        )
        page = browser.new_page(
            viewport={"width": 960, "height": 540},
            device_scale_factor=1
        )
        page.goto(html_path.as_uri(), wait_until="networkidle")

        # 폰트 및 Three.js 초기 렌더링 대기
        page.wait_for_timeout(800)

        # 공지 미리보기용으로 상단 버튼(헤더)과 하단 컨트롤바(푸터) 숨김 처리 및 수동 씬 제어 전환
        page.evaluate("""
            () => {
                if (typeof isPlaying !== 'undefined') isPlaying = false;
                const header = document.querySelector('header');
                const footer = document.querySelector('footer');
                if (header) header.style.display = 'none';
                if (footer) footer.style.display = 'none';
            }
        """)

        # 5개 씬을 순서대로 순회하며 3D 팝인·부유 애니메이션 프레임 캡처
        for scene_idx in range(5):
            page.evaluate(f"goToScene({scene_idx})")
            # 텍스트 CSS 진입 애니메이션이 선명하게 자리잡을 때까지 잠깐 대기
            page.wait_for_timeout(250)

            for step in range(frames_per_scene):
                # 상단 진행 바도 자연스럽게 차오르도록 동기화
                pct = ((step + 1) / frames_per_scene) * 100
                page.evaluate(f"document.getElementById('progressBar').style.width = '{pct}%'")

                png_bytes = page.screenshot(type="png")
                img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                img = img.resize((720, 405), Image.Resampling.LANCZOS)
                # GIF 용량 최적화 및 화질 유지
                frames.append(img.quantize(colors=128, method=Image.Quantize.MEDIANCUT))

                page.wait_for_timeout(frame_interval_ms)

        browser.close()

    # 무한 반복(loop=0) 애니메이션 GIF 저장
    frames[0].save(
        gif_path,
        save_all=True,
        append_images=frames[1:],
        duration=frame_interval_ms,
        loop=0,
        optimize=True,
    )
    size_mb = gif_path.stat().st_size / (1024 * 1024)
    print(f"✅ 자동재생 GIF 생성 완료: {gif_path.name} ({size_mb:.2f} MB)")
    return gif_path


def send_slack_notice(message: str, channel: str, gif_path: Path = None):
    """
    슬랙 채널에 공지 메시지와 자동 재생 미리보기(GIF)를 함께 전송합니다.
    """
    client = WebClient(token=SLACK_TOKEN)
    try:
        if gif_path and gif_path.exists():
            # 파일과 공지 본문(initial_comment)을 함께 업로드하면 메시지 하단에 즉시 자동 재생됨
            client.files_upload_v2(
                channel=channel,
                file=str(gif_path),
                filename="평택클러스터_8층_전기차충전구역_이용안내.gif",
                title="전기차 충전구역 이용 및 안전 수칙 (자동 재생 안내)",
                initial_comment=message,
            )
        else:
            client.chat_postMessage(channel=channel, text=message)
        print(f"📨 전송 완료: {channel}")
    except SlackApiError as e:
        print(f"⚠️ Error sending message to {channel} : {e.response['error']}")


def build_notice_body() -> str:
    """
    기존 클러스터 공지 양식 + HTML 내 전기차 충전구역 이용 안내 내용을 결합한 슬랙 마크다운 본문
    """
    header = "*📢 [공지｜컬리 평택클러스터 8층 전기차 충전구역 이용 및 안전 수칙 안내]*\n\n"

    notice_msg = (
        "1. *중요도* : 상\n"
        "2. *대상* : 평택 클러스터 임직원 전체\n"
        "3. *주요 내용*\n\n"
        "안녕하세요, 총무·시설 파트입니다.\n"
        "컬리 평택클러스터 8층 전기차 충전구역의 안전한 운영과 법령 준수를 위해 이용 수칙을 안내드립니다. "
        "구성원 여러분의 적극적인 협조 부탁드립니다.\n\n"
        "*① 이용 대상 및 구역 안내*\n"
        "• *위치* : 컬리 평택클러스터 8층 전기차 충전구역 (녹색 바탕·흰색 표시 및 안내표지 구역)\n"
        "• *이용 가능 차량* : 전기자동차, 외부충전식 하이브리드(PHEV)\n"
        "  _(※ 일반 내연기관차·일반 하이브리드·수소차 주차 불가)_\n\n"
        "*② 필수 이용 에티켓 (충전 방해 금지)*\n"
        "• *충전 완료 후 즉시 이동* : 다음 사용자를 위해 충전이 끝나면 차량을 즉시 이동해 주세요.\n"
        "• *주차 제한 시간 준수* : 급속 충전구역 *1시간*, 완속 충전구역 *전기차 14시간 · PHEV 7시간* 초과 시 단속 대상이 될 수 있습니다.\n"
        "• *구역 내 적치·통행 방해 금지* : 충전구역 및 진입로·출입통로에 박스, 파렛트, 개인 물품 등을 적치하거나 차량을 가로막지 마세요.\n\n"
        "*③ 화재 예방 및 안전 수칙*\n"
        "• *과충전 예방* : 완충 후 장시간 방치를 피하고, 평소 *80% 수준* 충전 관리를 권장합니다.\n"
        "• *구역 내 금연 및 화기 엄금* : 충전 중 미세 스파크나 가연성 가스 발생 시 화재·폭발 위험이 있으므로 충전구역 및 인근 흡연·화기 반입을 엄격히 금지합니다.\n"
        "• *사전 점검 및 정비 금지* : 충전 전 케이블·커넥터 파손 및 물기 여부를 확인하고, 충전 중 세차나 차량 정비 작업을 하지 마세요.\n\n"
        "*④ 법령 위반 시 과태료 안내*\n"
        "• 일반 차량 주차 · 충전 방해 · 시간 초과 : *10만 원*\n"
        "• 충전구역 구획선/표시 · 충전시설 훼손 : *20만 원* _(지자체 부과 기준에 따름)_\n\n"
        "*⑤ 이상 발견 시 제보 및 문의*\n"
        "• 충전기 고장, 케이블 손상, 시설 훼손, 불법 주차·방해 발견 시 *사진(차량번호·위치 포함)*을 촬영하여 공유해 주세요.\n\n"
        "*:slack: 문의 및 제보처 : 총무·시설 파트 담당자*\n\n"
        "감사합니다."
    )

    return header + notice_msg


def main():
    # 1. 공지 본문 생성
    body = build_notice_body()

    # 2. HTML -> 슬랙 미리보기 자동 재생 GIF 생성 (1회 생성 후 모든 채널에 재사용)
    gif_file = None
    try:
        gif_file = generate_autoplay_gif(HTML_PATH, GIF_PATH)
    except Exception as e:
        print(f"⚠️ GIF 변환 실패 (텍스트 공지만 전송합니다): {e}")

    # 3. 각 클러스터 슬랙 채널에 전송
    for cluster in clusters:
        send_slack_notice(body, cluster.channel, gif_file)


if __name__ == "__main__":
    main()
