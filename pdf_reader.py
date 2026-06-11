import os

import pytesseract

# Tesseract OCR binary: set the TESSERACT_CMD environment variable if tesseract
# is not on your PATH. On Windows the default install location is used as a
# fallback when it exists.
_TESSERACT_DEFAULT = r"C:\Program Files\Tesseract-OCR\tesseract.exe"
if os.environ.get("TESSERACT_CMD"):
    pytesseract.pytesseract.tesseract_cmd = os.environ["TESSERACT_CMD"]
elif os.name == "nt" and os.path.exists(_TESSERACT_DEFAULT):
    pytesseract.pytesseract.tesseract_cmd = _TESSERACT_DEFAULT

import pdfplumber
import json
import re
import requests
from io import BytesIO
import argparse

def clean_cell_text(cell_text):
    if cell_text:
        cell_text = cell_text.replace("-\n", "").replace("-\r", "").replace("-", "")
        return cell_text.strip()
    return ""

def split_into_paragraphs(text, sentence_limit=5):
    sentence_endings = re.compile(r'(?<!\d)\.(?!\d)(?!\w{2,4}\b)')
    sentences = sentence_endings.split(text)
    sentences = [s.strip() for s in sentences if s.strip()]
    paragraphs = ['.'.join(sentences[i:i + sentence_limit]) + '.' for i in range(0, len(sentences), sentence_limit)]
    return paragraphs

def extract_text_with_ocr(pdf_page, resolution=300, tess_lang='eng'):
    image = pdf_page.to_image(resolution=resolution)
    return pytesseract.image_to_string(image.original, lang=tess_lang)

def extract_text_and_tables_from_pdf_obj(pdf):
    content = []
    for page_number, page in enumerate(pdf.pages, start=1):
        page_data = {
            "page_number": page_number,
            "paragraphs": [],
            "tables": [],
            "layout": "single-column"
        }

        text = page.extract_text() or ''
        if not text.strip():
            text = extract_text_with_ocr(page)

        page_data["paragraphs"] = split_into_paragraphs(text)
  
        tables = page.extract_tables()
        for table in tables:
            cleaned = [[clean_cell_text(cell) for cell in row] for row in table]
            page_data["tables"].append(cleaned)
        content.append(page_data)
    return content

def extract_text_and_tables_from_pdf_url(pdf_url):
    response = requests.get(pdf_url)
    if response.status_code != 200:
        raise Exception(f"Failed to download PDF from {pdf_url}")
    with pdfplumber.open(BytesIO(response.content)) as pdf:
        return extract_text_and_tables_from_pdf_obj(pdf)

def extract_text_and_tables_from_pdf_file(pdf_path):
    with pdfplumber.open(pdf_path) as pdf:
        return extract_text_and_tables_from_pdf_obj(pdf)

def save_content_to_json(content, output_json_path):
    with open(output_json_path, 'w', encoding='utf-8') as f:
        json.dump(content, f, ensure_ascii=False, indent=4)

def process_single_url(url, url_id, output_dir):
    if not url_id:
        print("Error: id must be provided for a single URL.")
        return
    folder = os.path.join(output_dir, url_id)
    os.makedirs(folder, exist_ok=True)
    print(f"Processing URL {url} with id {url_id}...")
    content = extract_text_and_tables_from_pdf_url(url)
    out_path = os.path.join(folder, 'output.json')
    save_content_to_json(content, out_path)
    print(f"Saved to {out_path}")

def process_pdfs_from_urls_file(urls_file, output_dir):
    with open(urls_file, 'r', encoding='utf-8') as f:
        urls = json.load(f)
    # Use digit-only ids: later pipeline stages only process subdirectories
    # whose names are digits.
    for i, url in enumerate(urls, start=1):
        process_single_url(url, str(i), output_dir)

def process_local_pdf_file(pdf_file, output_dir, file_id=None):

    if not os.path.isfile(pdf_file):
        print(f"Error: file not found: {pdf_file}")
        return
    if not file_id:
 
        file_id = os.path.splitext(os.path.basename(pdf_file))[0]
    folder = os.path.join(output_dir, file_id)
    os.makedirs(folder, exist_ok=True)
    print(f"Processing local PDF {pdf_file} with id {file_id}...")
    content = extract_text_and_tables_from_pdf_file(pdf_file)
    out_path = os.path.join(folder, 'output.json')
    save_content_to_json(content, out_path)
    print(f"Saved to {out_path}")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="PDF Processor for extracting text and tables from URLs or local files.")
    parser.add_argument('--urls_file', type=str, help="Path to JSON file containing PDF URLs.")
    parser.add_argument('--url', type=str, help="A single PDF URL to process.")
    parser.add_argument('--id', type=str, help="The id associated with the single URL or local file.")
    parser.add_argument('--pdf_file', type=str, help="Path to a local PDF file to process.")
    parser.add_argument('--output_directory', type=str, required=True, help="Base directory to save outputs.")
    args = parser.parse_args()

    if args.url:
        if not args.id:
            print("Error: For a single URL, please provide an id using --id.")
        else:
            process_single_url(args.url, args.id, args.output_directory)
    elif args.urls_file:
        process_pdfs_from_urls_file(args.urls_file, args.output_directory)
    elif args.pdf_file:
        process_local_pdf_file(args.pdf_file, args.output_directory, args.id)
    else:
        print("Please provide --url, --urls_file, or --pdf_file.")