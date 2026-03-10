import csv
from seleniumbase import SB
from urllib.parse import urljoin


# -----------------------------
# Read URLs from CSV
# -----------------------------
def read_urls():
    urls = []

    with open("urls.csv", "r", encoding="utf-8") as f:
        reader = csv.reader(f)

        for row in reader:
            if not row:
                continue

            url = row[0].strip()

            if not url or url.lower() == "website":
                continue

            if not url.startswith("http"):
                url = "https://" + url

            urls.append(url)

    return urls


# -----------------------------
# Extract school links
# -----------------------------
def get_school_links(sb, url):
    school_links = []

    try:
        sb.open(url)
        sb.sleep(3)

        links = sb.find_elements("a")

        for link in links:
            try:
                text = link.text.strip()
                href = link.get_attribute("href")

                if not text or not href:
                    continue

                text_lower = text.lower()

                keywords = [
                    "school",
                    "elementary",
                    "middle",
                    "high",
                    "academy",
                    "kindergarten",
                    "pre-k",
                    "preschool",
                    "campus"
                ]

                if any(k in text_lower for k in keywords):
                    full_url = urljoin(url, href)

                    school_links.append({
                        "name": text,
                        "url": full_url,
                        "district": url
                    })

            except Exception:
                continue

    except Exception as e:
        print("Failed:", url, e)

    return school_links


# -----------------------------
# Save results to CSV
# -----------------------------
def save_results(data):
    with open("schools.csv", "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["district", "name", "url"]
        )

        writer.writeheader()

        for row in data:
            writer.writerow(row)


# -----------------------------
# Main Scraper
# -----------------------------
def main():
    urls = read_urls()
    print("Total districts:", len(urls))

    results = []

    with SB(headless=True) as sb:
        for i, url in enumerate(urls, start=1):

            print(f"Processing {i}/{len(urls)}:", url)

            schools = get_school_links(sb, url)

            results.extend(schools)

    save_results(results)

    print("Finished")
    print("Total schools found:", len(results))


# -----------------------------
# Run
# -----------------------------
if __name__ == "__main__":
    main()