import os
import sys
import io
import datetime
import urllib.request
from pathlib import Path
from dotenv import load_dotenv
from PIL import Image
from korean_lunar_calendar import KoreanLunarCalendar
from playwright.sync_api import sync_playwright
from slack_sdk import WebClient
from slack_sdk.errors import SlackApiError
from kurly import clusters


def get_annual_holidays(year: int) -> dict[str, str]:
    """
    매년 설 당일(음력 1월 1일)과 추석 당일(음력 8월 15일)의 양력 날짜를 자동 계산합니다.
    연도가 바뀌어도 코드를 수정할 필요가 없습니다.
    """
    cal = KoreanLunarCalendar()

    # 설 당일 (음력 1월 1일, 윤달 아님)
    cal.setLunarDate(year, 1, 1, False)
    seollal = cal.SolarIsoFormat()

    # 추석 당일 (음력 8월 15일, 윤달 아님)
    cal.setLunarDate(year, 8, 15, False)
    chuseok = cal.SolarIsoFormat()

    return {
        seollal: "설 당일",
        chuseok: "추석 당일",
    }


# 📆 오늘 날짜 확인 및 휴무일(설 당일, 추석 당일) 체크
today_date = datetime.date.today()
today_str = today_date.strftime("%Y-%m-%d")
ANNUAL_HOLIDAYS = get_annual_holidays(today_date.year)

if today_str in ANNUAL_HOLIDAYS:
    holiday_name = ANNUAL_HOLIDAYS[today_str]
    print(f"📢 오늘({today_str})은 {holiday_name} 휴무이므로 공지를 실행하지 않습니다.")
    sys.exit(0)

# 환경 변수에서 Slack 토큰 로드
load_dotenv()
SLACK_TOKEN = os.environ.get("SLACK_TOKEN")
if not SLACK_TOKEN:
    print("⚠️ SLACK_TOKEN 환경 변수가 설정되지 않았습니다.")
    sys.exit(1)

# 파일 경로 설정
BASE_DIR = Path(__file__).resolve().parent
HTML_PATH = BASE_DIR / "전기차 충전구역 이용 안내.html"
GIF_PATH = BASE_DIR / "ev_charging_guide_preview.gif"

# 🖼️ 함께 첨부할 외부 GIF
EXTRA_GIF_URL = "https://static.wixstatic.com/media/50072f_13185a0a0c534ec1aa83ca0567221595~mv2.gif"
EXTRA_GIF_PATH = BASE_DIR / "ev_charging_extra.gif"

# True: HTML로 만든 GIF + 외부 GIF 둘 다 전송 / False: 외부 GIF만 전송
USE_HTML_GIF = True


def download_gif(url: str, save_path: Path) -> Path:
    """
    외부 URL의 GIF를 내려받아 저장합니다. 실행할 때마다 새로 받습니다.
    """
    print("⬇️ 외부 GIF를 내려받는 중입니다...")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        data = response.read()

    # GIF 파일이 맞는지 확인 (오류 페이지가 저장되는 것을 방지)
    if not data.startswith((b"GIF87a", b"GIF89a")):
        raise ValueError("내려받은 파일이 GIF 형식이 아닙니다.")

    save_path.write_bytes(data)
    size_mb = len(data) / (1024 * 1024)
    print(f"✅ 외부 GIF 저장 완료: {save_path.name} ({size_mb:.2f} MB)")
    return save_path


def generate_autoplay_gif(
    html_path: Path,
    gif_path: Path,
    scene_hold_sec: float = 2.4,
    fps: int = 10,
) -> Path:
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
            args=["--use-gl=angle", "--use-angle=swiftshader", "--enable-webgl"],
        )
        page = browser.new_page(
            viewport={"width": 960, "height": 540},
            device_scale_factor=1,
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
                page.evaluate(
                    f"document.getElementById('progressBar').style.width = '{pct}%'"
                )

                png_bytes = page.screenshot(type="png")
                img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
                img = img.resize((720, 405), Image.Resampling.LANCZOS)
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


def send_slack_notice(message: str, channel: str, attachments: list[dict] = None):
    """
    슬랙 채널에 공지 메시지와 GIF(여러 개 가능)를 한 번에 전송합니다.
    """
    client = WebClient(token=SLACK_TOKEN)
    try:
        if attachments:
            client.files_upload_v2(
                channel=channel,
                # 원본 목록이 바뀌지 않도록 복사해서 전달
                file_uploads=[dict(item) for item in attachments],
                initial_comment=message,
            )
        else:
            client.chat_postMessage(channel=channel, text=message)
        print(f"📨 전송 완료: {channel}")
    except SlackApiError as e:
        error_detail = e.response.get("error", str(e)) if e.response else str(e)
        print(f"⚠️ Error sending message to {channel} : {error_detail}")


def build_notice_body() -> str:
    PAGE_URL = None  # 링크 연결 시 URL 입력

    if PAGE_URL:
        header = f"*[공지 ｜ <{PAGE_URL}|8층 전기차 충전구역 이용 안내>]*\n\n"
    else:
        header = "*[공지 ｜ 8층 전기차 충전구역 이용 안내]*\n\n"

    notice_msg = (
        "1. *중요도* : 중\n"
        "2. *대상* : 평택 클러스터 구성원 전체\n"
        "3. *주요 내용*\n\n"
        "안녕하세요? 평택 클러스터 구성원 여러분!\n"
        "안전하고 쾌적한 8층 주차장 운영을 위해 전기차 충전구역 핵심 수칙을 안내드립니다.\n\n"
        ":one: *전기차 · PHEV 전용 (일반 차량 주차 불가)*\n"
        "> - 8층 충전구역 내 일반 내연기관·하이브리드·수소차 주차 시 과태료(*10만 원*) 부과\n\n"
        ":two: *완충 후 즉시 이동 (주차 시간 제한)*\n"
        "> - *급속 1시간* / *완속 14시간* (PHEV 7시간) 초과 주차 및 구역 내 물품 적치 금지\n\n"
        ":three: *화재 예방 및 이상 제보*\n"
        "> - *80% 충전* 권장, 구역 내 *절대 금연* (시설 훼손 시 과태료 *20만 원*)\n"
        "> - 고장·불법주차 발견 시 *사진(차량번호·위치)* 촬영 후 담당자에게 제보\n\n"
        "*:slack: 문의사항 :*\n"
        "인사총무_시설담당자 : <@U05NXEAL43E>, <@U04RT8X7D9N>, <@U0AVA703U21>"
    )

    return header + notice_msg


def main():
    # 1. 공지 본문 생성
    body = build_notice_body()
    attachments = []

    # 2. HTML -> 자동 재생 GIF 생성 (1회 생성 후 모든 채널에 재사용)
    if USE_HTML_GIF:
        try:
            gif_file = generate_autoplay_gif(HTML_PATH, GIF_PATH)
            attachments.append({
                "file": str(gif_file),
                "filename": "평택클러스터_8층_전기차충전구역_이용안내.gif",
                "title": "전기차 충전구역 이용 및 안전 수칙 (자동 재생 안내)",
            })
        except Exception as e:
            print(f"⚠️ HTML GIF 변환 실패: {e}")

    # 3. 외부 GIF 내려받기
    try:
        extra_file = download_gif(EXTRA_GIF_URL, EXTRA_GIF_PATH)
        attachments.append({
            "file": str(extra_file),
            "filename": "전기차충전구역_추가안내.gif",
            "title": "전기차 충전구역 추가 안내",
        })
    except Exception as e:
        print(f"⚠️ 외부 GIF 다운로드 실패: {e}")

    # 4. 각 클러스터 슬랙 채널에 전송
    for cluster in clusters:
        send_slack_notice(body, cluster.channel, attachments)


if __name__ == "__main__":
    main()
