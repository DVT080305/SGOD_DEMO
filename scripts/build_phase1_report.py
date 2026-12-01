"""Create the phase-one literature overview and acceptance report from verified artifacts."""
from pathlib import Path
import argparse, html, json, sys
from datetime import datetime, timedelta, timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak
from reportlab.graphics.shapes import Drawing, Rect, String
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"src"))
from sgod.preprocessing.interim import LABELS, file_sha256
from sgod.preprocessing.features import FEATURE_NAMES

def number(value):
    return f"{int(value):,}".replace(",",".")

def make_report(manifest_path, output):
    m=json.loads(manifest_path.read_text(encoding="utf-8"))
    if m["status"]!="verified" or not all(m["acceptance"]["checks"].values()):
        raise ValueError("Only accepted phase-one artifacts may be reported")
    refs=json.loads((ROOT/"docs/references.json").read_text(encoding="utf-8"))
    for name,filename in (("Arial","arial.ttf"),("Arial-Bold","arialbd.ttf")):
        pdfmetrics.registerFont(TTFont(name,str(Path("C:/Windows/Fonts")/filename)))
    pdfmetrics.registerFontFamily("Arial",normal="Arial",bold="Arial-Bold",italic="Arial",boldItalic="Arial-Bold")
    body=ParagraphStyle("Body",fontName="Arial",fontSize=10.3,leading=14.6,spaceAfter=8)
    title=ParagraphStyle("Title",parent=body,fontName="Arial-Bold",fontSize=19,leading=24,spaceAfter=9)
    heading=ParagraphStyle("Heading",parent=body,fontName="Arial-Bold",fontSize=13,leading=17,spaceBefore=9,spaceAfter=8)
    small=ParagraphStyle("Small",parent=body,fontSize=8.2,leading=11)
    cell=ParagraphStyle("Cell",parent=body,fontSize=9.0,leading=12,spaceAfter=0)
    story=[];text_source=[]
    def p(text,style=body):
        story.append(Paragraph(text,style));text_source.append(text.replace("<br/>","\n"))
    def h(text):
        p(text,heading)
    def table(rows,widths):
        content=[[Paragraph(html.escape(str(v)),cell) for v in row] for row in rows]
        t=Table(content,colWidths=widths,repeatRows=1,hAlign="LEFT")
        t.setStyle(TableStyle([
            ("BACKGROUND",(0,0),(-1,0),colors.HexColor("#E9EEF4")),
            ("GRID",(0,0),(-1,-1),0.4,colors.HexColor("#D9D9D9")),
            ("VALIGN",(0,0),(-1,-1),"MIDDLE"),
            ("LEFTPADDING",(0,0),(-1,-1),7),("RIGHTPADDING",(0,0),(-1,-1),7),
            ("TOPPADDING",(0,0),(-1,-1),6),("BOTTOMPADDING",(0,0),(-1,-1),6),
        ]))
        story.append(t);story.append(Spacer(1,9))
        text_source.extend(" | ".join(str(v) for v in row) for row in rows)
    def page():
        story.append(PageBreak())

    p("Báo cáo giai đoạn 1",title)
    p("Chuẩn bị dữ liệu CAN cho hệ thống IDS và Federated Learning",heading)
    p("Dự án SGOD - Nhóm 6. Kết quả gồm tổng quan tài liệu, pipeline tiền xử lý, dữ liệu cho mô hình và báo cáo kiểm chứng. "
      "Giai đoạn này hoàn tất chuẩn bị đầu vào; huấn luyện IDS, vòng lặp FL và tích hợp Blockchain thuộc các giai đoạn tiếp theo.")
    h("1 Tổng quan tài liệu")
    p("<b>CAN và phát hiện xâm nhập.</b> Car-Hacking Dataset cung cấp timestamp, CAN ID, DLC, dữ liệu payload và cờ R/T. "
      "R biểu thị frame bình thường; T biểu thị frame được chèn. Tập dữ liệu có các kịch bản DoS, Fuzzy, giả mạo Gear và RPM. "
      "Pipeline giữ nguyên ngữ nghĩa cờ và gán loại tấn công theo nguồn file, thay vì gán mọi dòng trong file tấn công thành bất thường. [1]")
    p("Trong mạng điều khiển phân tán trên xe, các bộ điều khiển trao đổi thông điệp trên CAN. "
      "Nghiên cứu nguồn nêu hạn chế về mã hóa và xác thực người gửi của CAN truyền thống, tạo điều kiện cho tấn công chèn thông điệp. "
      "Song, Woo và Kim nghiên cứu IDS dựa trên DCNN để học mẫu lưu lượng CAN và phát hiện thông điệp chèn. "
      "Công trình là cơ sở tham khảo cho Baseline ở giai đoạn 2; pipeline hiện tại chưa thực hiện thực nghiệm mô hình. [9]")
    p("<b>Federated Learning.</b> McMahan và cộng sự mô tả việc giữ dữ liệu phân tán ở thiết bị, huấn luyện cục bộ "
      "và tổng hợp các cập nhật để học mô hình dùng chung. Flower cung cấp cơ chế client/server để triển khai quá trình này. "
      "Trong dự án, dữ liệu được phân vùng mô phỏng thành ba client; chưa coi đó là ba xe thu thập độc lập. [2,3]")
    p("<b>Blockchain và an toàn mô hình.</b> NIST mô tả blockchain như sổ cái phân tán có tính phát hiện và chống sửa đổi. "
      "Hash hỗ trợ đối chiếu tính toàn vẹn của đối tượng. Cần phân biệt việc một cập nhật giữ nguyên hash với việc cập nhật đó có ích hay độc hại: "
      "model poisoning là một loại tấn công học máy riêng. Giai đoạn 3 sẽ cần cả cơ chế kiểm chứng trước tổng hợp và kịch bản kiểm thử phù hợp. [4,5]")
    p("<b>Chuẩn hóa và leakage.</b> Thống kê tiền xử lý phải học từ Train rồi áp dụng nhất quán cho Validation và Test. "
      "Standardization sử dụng mean và phương sai; pipeline triển khai công thức tương đương ddof=0 và không học thống kê từ các tập giữ lại. [6,7]")
    h("2 Kiểm tra và làm sạch nguồn")
    p("Đã kiểm tra toàn bộ năm file gốc và lưu SHA-256. Có 17.558.346 frame hợp lệ cùng một dòng Normal cuối thiếu thông tin. "
      "Bốn file tấn công chứa đoạn cuối gồm 891.068 frame Normal giống nhau từng byte. Giữ một bản, loại ba bản sao khỏi dữ liệu dẫn xuất "
      "và bỏ riêng dòng thiếu thông tin. Còn 14.885.142 frame duy nhất theo quy tắc bản ghi tuyệt đối gồm timestamp và nội dung CAN.")
    p("File gốc được giữ nguyên. Các CSV trung gian vẫn có thể mở để kiểm tra; đầu vào huấn luyện được lưu bằng NumPy NPY để đọc theo memory map.")

    page()
    h("3 Đặc trưng và ngữ cảnh nhân quả")
    p("Đầu vào gồm <b>24 đặc trưng</b>. CAN ID được biểu diễn bằng 11 bit do dữ liệu đã kiểm tra chỉ có ID từ 0 đến 2047. "
      "Nhóm bit giữ giá trị 0/1; 13 biến số còn lại được chuẩn hóa. Đây là lựa chọn kỹ thuật được chốt trước huấn luyện, không phải cấu hình bắt buộc của đề cương.")
    table([
        ["Nhóm","Số biến","Ý nghĩa"],
        ["CAN ID dạng bit","11","Giữ thông tin định danh, không giả định khoảng cách số học giữa các CAN ID"],
        ["DLC và payload","9","DLC cùng 8 byte; phần byte thiếu đệm 0 và giữ DLC để xác định vị trí đệm"],
        ["Thời gian và tần suất","4","Delta giữa frame, lượng frame 100 ms, lượng cùng ID 100 ms, delta cùng ID; hai delta chặn tối đa 100 ms"],
    ],[115,55,330])
    p("Mỗi đặc trưng chỉ dùng frame hiện tại và lịch sử trong cùng khối. Số đếm dùng cửa sổ [t - 100 ms, t]. "
      "Tên file, dòng nguồn, mã khối, flag, label và timestamp tuyệt đối không nằm trong ma trận đầu vào mô hình.")
    table([
        ["Thông số","Giá trị"],
        ["Độ dài và stride","64 frame; stride 32, áp dụng nhất quán cho Train/Validation/Test"],
        ["Giới hạn thời lượng sequence","250 ms từ frame đầu đến frame cuối"],
        ["Warmup trong mỗi khối","100 ms trước khi bắt đầu lấy sequence"],
        ["Ngữ cảnh thông tin tối đa","350 ms, gồm tối đa 250 ms sequence và 100 ms đặc trưng quá khứ"],
        ["Khoảng đệm giữ lại","1 giây mỗi bên ranh giới; không nối sequence qua khối, client hoặc split"],
        ["Nhãn sequence","Nhãn của frame cuối; bài toán phân loại frame hiện tại từ ngữ cảnh quá khứ"],
    ],[180,320])
    p("Train được chia thành các khối khoảng 30 giây, có ranh giới tại khoảng Normal giữa các cụm frame tấn công. "
      "Tính đặc trưng lại từ đầu từng khối bảo đảm client không cần lịch sử của client khác. Warmup và giới hạn span được kiểm tra cho toàn bộ sequence.")

    page()
    h("4 Chia tập theo thời gian")
    p("Chia theo thời lượng 70/15/15 trong từng đoạn ghi, dịch một số ranh giới vào khoảng chỉ có Normal. "
      "44.335 frame Normal ở vùng đệm không được dùng. Mọi frame tấn công được giữ lại trong các tập. "
      "Các tỷ lệ frame thực tế có thể khác nhẹ tỷ lệ thời lượng do mật độ lưu lượng thay đổi.")
    rows=[["Nhãn","Train","Validation","Test"]]
    for label in LABELS:
        rows.append([label]+[number(m["splits"][s]["frame_class_counts"][label]) for s in ("train","validation","test")])
    rows.append(["Tổng frame"]+[number(m["splits"][s]["frame_count"]) for s in ("train","validation","test")])
    table(rows,[110,130,130,130])
    h("Phân bố frame tấn công theo thời gian")
    summary_path=Path(m["split_proposal"]).parent/"summary.json"
    temporal=json.loads(summary_path.read_text(encoding="utf-8"))
    drawing=Drawing(500,148)
    names=["DoS","Normal chung","Fuzzy","Gear","RPM","Normal riêng"]
    for r,(name,profile) in enumerate(zip(names,temporal["recording_profiles"])):
        y=120-r*17
        drawing.add(String(0,y+2,name,fontName="Arial",fontSize=8.5))
        for i,b in enumerate(profile["normalized_5percent_time_bins"]):
            ratio=1-b["Normal"]/b["frame_count"] if b["frame_count"] else 0
            fill=colors.Color(0.95-0.40*ratio,0.95-0.75*ratio,0.95-0.75*ratio)
            drawing.add(Rect(108+i*18,y,17,12,fillColor=fill,strokeColor=colors.white,strokeWidth=0.2))
    for i,value in enumerate((0,25,50,75,100)):
        drawing.add(String(108+i*90,10,str(value)+"%",fontName="Arial",fontSize=8))
    drawing.add(String(108,137,"Mỗi ô tương ứng 5% thời lượng; màu đậm hơn khi tỷ lệ tấn công cao hơn",fontName="Arial",fontSize=8))
    story.append(drawing)
    p("Cụm tấn công được suy ra bằng khoảng ngắt lớn hơn 1 giây giữa các frame T, không phải ID sự kiện vật lý có sẵn. "
      "Cả 1.200 cụm suy ra đều có ít nhất một sequence kết thúc bằng frame tấn công. Quy tắc chia không sử dụng kết quả dự đoán của mô hình.")

    page()
    h("5 Sequence và phân vùng client")
    rows=[["Nhãn sequence","Train","Validation","Test"]]
    for label in LABELS:
        rows.append([label]+[number(m["splits"][s]["sequence_class_counts"][label]) for s in ("train","validation","test")])
    rows.append(["Tổng sequence"]+[number(m["splits"][s]["sequence_count"]) for s in ("train","validation","test")])
    table(rows,[110,130,130,130])
    p("Các client nhận khối thời gian nguyên vẹn, cân bằng kích thước và phân bố nhãn trên Train với seed 2026. "
      "Từng frame Train chỉ thuộc một client. Baseline dùng chính hợp các sequence toàn cục được ánh xạ vào các client, tránh so sánh hai tập huấn luyện khác nhau.")
    rows=[["Client","Số frame","Số sequence","Số khối"]]
    for cid,c in m["clients"].items():
        rows.append([cid,number(c["frame_count"]),number(c["sequence_count"]),number(c["block_count"])])
    table(rows,[80,155,155,110])
    p("Scaler toàn cục được ghép từ số lượng, mean và M2 của các khối Train theo từng client. "
      "Công thức này cho cùng thống kê quần thể như fit trên hợp Train, không dùng Validation/Test. Các bit CAN ID không bị standardize. "
      "Bước mô phỏng này không tự mang lại bảo đảm differential privacy.")
    h("6 Kiểm chứng nghiệm thu")
    p("Đã kiểm tra SHA-256 nguồn và đầu ra; tính hữu hạn của ma trận; thống kê scaler độc lập; biên sequence và warmup; "
      "trùng UID frame giữa các split; trùng SHA-256 của nội dung sequence sau chuẩn hóa; tính rời nhau của client và tính đồng nhất pool Train giữa Baseline/FL.")
    p("Các kiểm tra trong acceptance.json đều đạt. Giá trị lớn nhất của |mean| ở biến số Train sau chuẩn hóa là "
      f"<b>{m['acceptance']['max_numeric_train_mean_abs']:.3g}</b>; độ lệch phương sai so với 1 là "
      f"<b>{m['acceptance']['max_numeric_train_variance_deviation']:.3g}</b>.")
    p("Dataset loader đọc memory map và trả batch NumPy có dạng (batch, 64, 24), cùng nhãn int64. "
      "Có thể dùng giao diện __len__/__getitem__ với cơ chế ghép batch của PyTorch ở giai đoạn 2. Chưa thực hiện benchmark huấn luyện. [8]")

    page()
    h("7 Tái lập và bàn giao")
    p("Môi trường được ghi bằng requirements.txt; cấu hình đóng băng tại configs/phase1.json. "
      "Mỗi lần chạy tạo thư mục mới. Manifest lưu hash mã nguồn, cấu hình, input, scaler, các mảng và ánh xạ nguồn.")
    p("<b>Chạy lại:</b><br/>.venv\\Scripts\\python.exe scripts/prepare_phase1.py --config configs/phase1.json<br/>"
      "<b>Kiểm tra:</b><br/>.venv\\Scripts\\python.exe scripts/prepare_phase1.py --verify-manifest data/manifests/"
      +html.escape(m["run_id"])+".json",small)
    p("Kết quả được giữ theo mã lần chạy "+html.escape(m["run_id"])+". "
      "Danh sách file huấn luyện phải lấy từ manifest; không gộp cả CSV và CSV.gz thành hai bản dữ liệu. "
      "Các mảng NPY dùng cho mô hình; CSV trung gian phục vụ kiểm tra và đối chiếu.")
    h("Giới hạn và công việc giai đoạn 2")
    p("Đánh giá giữ lại các khoảng thời gian khác trong cùng bản ghi, chưa chứng minh tổng quát sang xe mới hoặc phiên thu độc lập. "
      "Kiểm tra trùng sequence là kiểm tra chính xác trên đầu vào đã chuẩn hóa; không chứng nhận mọi kiểu gần trùng sau dịch timestamp đều vắng mặt. "
      "SHA-256 cục bộ ghi nhận phiên bản file, không thay thế checksum bản phát hành chính thức.")
    p("Giai đoạn 2 bắt đầu từ CNN Baseline, đánh giá bằng Validation và so sánh với FL trên cùng Test đã cố định. "
      "Cần báo cáo Macro F1, Precision/Recall/F1 từng lớp, confusion matrix, độ trễ và băng thông theo đề cương. "
      "Giai đoạn 1 chưa huấn luyện mô hình và chưa triển khai Blockchain.")
    h("Tài liệu tham khảo")
    for ref in refs:
        p(f"[{ref['id']}] {html.escape(ref['title'])}<br/>"
          f"<link href=\"{html.escape(ref['url'],quote=True)}\" color=\"#174A80\">{html.escape(ref['url'])}</link>",small)
    p("Tài liệu yêu cầu nội bộ: Nhóm 6 2026 2027 SGOD.docx. Nguồn công khai được đối chiếu ngày 21/11/2026.",small)

    def footer(canvas,doc):
        canvas.setFont("Arial",8);canvas.setFillColor(colors.HexColor("#555555"))
        canvas.drawString(47,25,"SGOD - Giai đoạn 1")
        canvas.drawRightString(A4[0]-47,25,"Trang "+str(doc.page))
    output.parent.mkdir(parents=True,exist_ok=True)
    if output.exists() or output.with_suffix(".txt").exists():
        raise ValueError("Refusing to overwrite an existing report")
    SimpleDocTemplate(str(output),pagesize=A4,leftMargin=47,rightMargin=47,topMargin=42,bottomMargin=43,
                      title="Báo cáo giai đoạn 1 SGOD",author="Nhóm 6 SGOD").build(story,onFirstPage=footer,onLaterPages=footer)
    text_path=output.with_suffix(".txt")
    text_path.write_text("\n\n".join(text_source)+"\n",encoding="utf-8")
    print("PDF_REPORT",output)
    print("TEXT_REPORT",text_path)
    return output

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest",type=Path,required=True)
    parser.add_argument("--output",type=Path,default=ROOT/"docs/bao_cao_giai_doan_1.pdf")
    args=parser.parse_args()
    make_report(args.manifest,args.output)
if __name__=="__main__":
    main()
