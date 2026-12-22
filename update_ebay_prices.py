import os
import re
import time
import statistics
import urllib.parse
import requests
from bs4 import BeautifulSoup
from supabase import create_client, Client

# Configuration depuis les secrets GitHub
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_KEY = os.environ.get("SUPABASE_KEY")
SCRAPERAPI_KEY = os.environ.get("SCRAPERAPI_KEY")

if not SUPABASE_URL or not SUPABASE_KEY:
    raise ValueError("Les variables d'environnement SUPABASE_URL et SUPABASE_KEY sont requises.")

supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept-Language": "fr-FR,fr;q=0.9,en-US;q=0.8,en;q=0.7",
}

def extract_price(price_text: str):
    """Nettoie le texte d'un prix eBay (ex: '149,90 EUR') et retourne un float."""
    if not price_text or "à" in price_text.lower():
        return None
    cleaned = price_text.replace("\xa0", "").replace(" ", "").replace("EUR", "").replace("€", "").strip()
    if "," in cleaned and "." in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    match = re.search(r"\d+(\.\d+)?", cleaned)
    if match:
        val = float(match.group(0))
        if 5.0 <= val <= 5000.0:  # Filtre anti-aberration
            return val
    return None

def get_ebay_median_price(query: str, max_retries: int = 2):
    """Récupère les annonces en vente sur eBay France via ScraperAPI et retourne la médiane."""
    encoded = urllib.parse.quote_plus(query)
    # Sans LH_Sold/LH_Complete pour éviter la page de connexion eBay ; tri par prix croissant
    ebay_url = f"https://www.ebay.fr/sch/i.html?_nkw={encoded}&_sop=15"

    for attempt in range(1, max_retries + 1):
        try:
            if SCRAPERAPI_KEY:
                params = {
                    "api_key": SCRAPERAPI_KEY,
                    "url": ebay_url,
                }
                resp = requests.get("https://api.scraperapi.com/", params=params, timeout=60)
            else:
                resp = requests.get(ebay_url, headers=HEADERS, timeout=15)

            if resp.status_code == 200:
                soup = BeautifulSoup(resp.text, "html.parser")
                items = soup.select(".s-item")
                if not items:
                    items = soup.select(".s-card, li.s-card")

                print(f"  [DEBUG] Titre page : {soup.title.string.strip() if soup.title and soup.title.string else 'Aucun'}")
                print(f"  [DEBUG] Nombre d'éléments trouvés : {len(items)}")

                prices = []

                for item in items:
                    title_el = item.select_one(".s-item__title, .s-card__title")
                    price_el = item.select_one(".s-item__price, .s-card__price")
                    if not title_el or not price_el:
                        continue

                    raw_title = title_el.get_text(strip=True)
                    raw_price = price_el.get_text(strip=True)
                    title = raw_title.lower()

                    if "shop on ebay" in title or "vide" in title or "uniquement" in title or "protection" in title:
                        continue

                    price = extract_price(raw_price)
                    if price:
                        prices.append(price)
                    else:
                        print(f"  [DEBUG] Prix ignoré : '{raw_price}' ({raw_title[:40]})")

                    if len(prices) >= 10:
                        break

                # Plan B infaillible si les sélecteurs HTML ont changé
                if not prices:
                    text = soup.get_text(" ", strip=True)
                    euro_matches = re.findall(r"\b(\d{1,4}(?:[.,]\d{2})?)\s*(?:EUR|€)", text)
                    print(f"  [DEBUG] Plan B - prix € bruts trouvés : {euro_matches[:15]}")
                    for raw_m in euro_matches:
                        val = extract_price(raw_m)
                        if val:
                            prices.append(val)
                        if len(prices) >= 10:
                            break

                if not prices:
                    return None

                print(f"  [DEBUG] Prix retenus ({len(prices)}) : {prices}")
                return round(statistics.median(prices), 2)

            print(f"  [HTTP {resp.status_code}] pour '{query}' (tentative {attempt}/{max_retries}) -> {resp.text[:200]}")
            if attempt < max_retries:
                time.sleep(3)

        except Exception as e:
            print(f"  [Erreur] pour '{query}' (tentative {attempt}/{max_retries}) : {e}")
            if attempt < max_retries:
                time.sleep(3)

    return None

def main():
    print("Chargement de l'inventaire depuis Supabase...")
    response = supabase.table("inventaire").select("*").execute()
    rows = response.data or []
    print(f"{len(rows)} lignes trouvées dans la table 'inventaire'.")

    if not SCRAPERAPI_KEY:
        print("⚠️ Attention : SCRAPERAPI_KEY non détectée, tentative en direct (risque de HTTP 403).")

    updated_count = 0
    skipped_sold = 0
    price_cache = {}  # Évite de payer 2 requêtes si un même produit apparaît 2 fois

    for row in rows:
        item_id = row.get("id")
        statut = str(row.get("statut") or "").strip().lower()
        if statut == "vendu":
            skipped_sold += 1
            continue

        type_article = (row.get("type") or "").strip()
        nom = (row.get("nom") or row.get("produit") or "").strip()
        query = f"{type_article} {nom}".strip()
        if not query or item_id is None:
            continue

        print(f"\nRecherche eBay : {query}")

        if query in price_cache:
            median_price = price_cache[query]
            print(f"  -> (En cache) Prix réutilisé : {median_price} €")
        else:
            median_price = get_ebay_median_price(query)
            price_cache[query] = median_price
            time.sleep(2)

        if median_price is not None:
            supabase.table("inventaire").update({"prixMarche": median_price}).eq("id", item_id).execute()
            print(f"  -> Mis à jour dans Supabase : {median_price} €")
            updated_count += 1
        else:
            print("  -> Aucun prix exploitable trouvé (ignoré)")

    print(f"\nTerminé ! {updated_count} articles mis à jour ({skipped_sold} articles vendus ignorés).")

if __name__ == "__main__":
    main()
