"""
Google Scholar Search MCP Server

A FastMCP server that searches Google Scholar using browser automation with Playwright.
Supports pagination to retrieve multiple pages of search results.
"""

import asyncio
import logging
from typing import List, Optional, Dict, Any
from urllib.parse import quote_plus

from playwright.async_api import async_playwright, Browser, Page, TimeoutError as PlaywrightTimeout
from fastmcp import FastMCP
from pydantic import BaseModel, Field

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize FastMCP server
mcp = FastMCP("Google Scholar Search")


class ScholarArticle(BaseModel):
    """Model representing a Google Scholar search result."""
    
    title: str = Field(description="Article title")
    authors: Optional[str] = Field(default=None, description="Article authors")
    year: Optional[str] = Field(default=None, description="Publication year")
    venue: Optional[str] = Field(default=None, description="Publication venue (journal/conference)")
    citations: Optional[int] = Field(default=None, description="Number of citations")
    snippet: Optional[str] = Field(default=None, description="Article snippet/abstract preview")
    link: Optional[str] = Field(default=None, description="Link to the article")
    pdf_link: Optional[str] = Field(default=None, description="Direct PDF link if available")


class ScholarSearchResult(BaseModel):
    """Model representing the complete search results."""
    
    query: str = Field(description="Original search query")
    total_results: int = Field(description="Total number of results retrieved")
    pages_searched: int = Field(description="Number of pages searched")
    articles: List[ScholarArticle] = Field(description="List of articles found")


class ScholarScraper:
    """Browser automation class for scraping Google Scholar."""
    
    def __init__(self):
        self.browser: Optional[Browser] = None
        self.playwright = None
    
    async def __aenter__(self):
        """Initialize browser on context entry."""
        self.playwright = await async_playwright().start()
        # Launch browser with headless mode
        self.browser = await self.playwright.chromium.launch(
            headless=True,
            args=[
                '--disable-blink-features=AutomationControlled',
                '--disable-dev-shm-usage',
                '--no-sandbox',
            ]
        )
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        """Clean up browser on context exit."""
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
    
    async def _setup_page(self, page: Page):
        """Configure page to avoid detection."""
        # Remove webdriver flags
        await page.add_init_script("""
            Object.defineProperty(navigator, 'webdriver', {
                get: () => undefined
            });
        """)
        
        # Set realistic viewport
        await page.set_viewport_size({"width": 1920, "height": 1080})
        
        # Set user agent
        await page.set_extra_http_headers({
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8',
            'Accept-Language': 'en-US,en;q=0.9',
            'Accept-Encoding': 'gzip, deflate, br',
            'DNT': '1',
            'Connection': 'keep-alive',
            'Upgrade-Insecure-Requests': '1'
        })
    
    async def _extract_article_info(self, result_element) -> Optional[ScholarArticle]:
        """Extract information from a single search result element."""
        try:
            # Extract title
            title_elem = await result_element.query_selector('h3.gs_rt')
            if not title_elem:
                return None
            
            title_text = await title_elem.inner_text()
            # Clean title (remove [PDF], [BOOK] tags etc)
            title = title_text.strip()
            
            # Extract link
            link = None
            link_elem = await title_elem.query_selector('a')
            if link_elem:
                link = await link_elem.get_attribute('href')
            
            # Extract authors, year, and venue
            authors = None
            year = None
            venue = None
            
            author_elem = await result_element.query_selector('.gs_a')
            if author_elem:
                author_text = await author_elem.inner_text()
                # Parse author line: "Authors - Venue, Year - Publisher"
                parts = author_text.split(' - ')
                if len(parts) >= 1:
                    authors = parts[0].strip()
                if len(parts) >= 2:
                    venue_year = parts[1].strip()
                    # Try to extract year
                    import re
                    year_match = re.search(r'\b(19|20)\d{2}\b', venue_year)
                    if year_match:
                        year = year_match.group(0)
                        venue = venue_year.replace(year, '').strip(', ')
                    else:
                        venue = venue_year
            
            # Extract snippet
            snippet = None
            snippet_elem = await result_element.query_selector('.gs_rs')
            if snippet_elem:
                snippet = await snippet_elem.inner_text()
            
            # Extract citation count
            citations = None
            cite_elem = await result_element.query_selector('.gs_fl a')
            if cite_elem:
                cite_text = await cite_elem.inner_text()
                if 'Cited by' in cite_text:
                    import re
                    cite_match = re.search(r'Cited by (\d+)', cite_text)
                    if cite_match:
                        citations = int(cite_match.group(1))
            
            # Extract PDF link
            pdf_link = None
            pdf_elem = await result_element.query_selector('.gs_ggs a')
            if pdf_elem:
                pdf_link = await pdf_elem.get_attribute('href')
            
            return ScholarArticle(
                title=title,
                authors=authors,
                year=year,
                venue=venue,
                citations=citations,
                snippet=snippet,
                link=link,
                pdf_link=pdf_link
            )
        except Exception as e:
            logger.warning(f"Error extracting article info: {e}")
            return None
    
    async def search(
        self,
        query: str,
        max_pages: int = 1,
        results_per_page: int = 10,
        delay_between_pages: float = 2.0
    ) -> ScholarSearchResult:
        """
        Search Google Scholar for the given query.
        
        Args:
            query: Search query string
            max_pages: Maximum number of pages to scrape
            results_per_page: Number of results per page (10 or 20)
            delay_between_pages: Delay in seconds between page requests
        
        Returns:
            ScholarSearchResult containing all found articles
        """
        if not self.browser:
            raise RuntimeError("Browser not initialized. Use async context manager.")
        
        articles: List[ScholarArticle] = []
        page = await self.browser.new_page()
        pages_searched = 0
        
        try:
            await self._setup_page(page)
            
            # Build initial search URL
            base_url = "https://scholar.google.com/scholar"
            encoded_query = quote_plus(query)
            
            for page_num in range(max_pages):
                start_index = page_num * results_per_page
                search_url = f"{base_url}?q={encoded_query}&start={start_index}&num={results_per_page}"
                
                logger.info(f"Fetching page {page_num + 1}/{max_pages}: {search_url}")
                logger.info(f"URL parameters: start={start_index}, num={results_per_page}")
                
                # Navigate to search page with retries
                max_retries = 2
                page_loaded = False
                
                for retry in range(max_retries):
                    try:
                        await page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
                        # Additional wait for dynamic content
                        await asyncio.sleep(2)
                        page_loaded = True
                        break
                    except PlaywrightTimeout:
                        if retry < max_retries - 1:
                            logger.warning(f"Timeout loading page {page_num + 1}, retrying... ({retry + 1}/{max_retries})")
                            await asyncio.sleep(3)
                        else:
                            logger.warning(f"Failed to load page {page_num + 1} after {max_retries} attempts")
                
                if not page_loaded:
                    break
                
                # Wait for results to load
                try:
                    await page.wait_for_selector('.gs_r.gs_or.gs_scl', timeout=10000)
                except PlaywrightTimeout:
                    logger.warning(f"No results found on page {page_num + 1}")
                    break
                
                # Check for CAPTCHA or blocking
                captcha = await page.query_selector('#gs_captcha_f')
                if captcha:
                    logger.error("CAPTCHA detected. Cannot continue.")
                    break
                
                # Extract all result elements
                result_elements = await page.query_selector_all('.gs_r.gs_or.gs_scl')
                
                if not result_elements:
                    logger.info(f"No more results found on page {page_num + 1}")
                    break
                
                # Count articles before extraction
                articles_before = len(articles)
                
                # Extract information from each result
                for elem in result_elements:
                    article = await self._extract_article_info(elem)
                    if article:
                        articles.append(article)
                
                articles_extracted = len(articles) - articles_before
                pages_searched += 1
                
                logger.info(f"Extracted {articles_extracted} results from page {page_num + 1}")
                logger.info(f"Total articles so far: {len(articles)}")
                
                # If we didn't get any results, stop
                if articles_extracted == 0:
                    logger.warning(f"No articles extracted from page {page_num + 1}, stopping")
                    break
                
                # Delay before next page (if not the last page)
                if page_num < max_pages - 1:
                    logger.info(f"Waiting {delay_between_pages} seconds before next page...")
                    await asyncio.sleep(delay_between_pages)
            
            logger.info(f"Search completed: {len(articles)} total articles from {pages_searched} pages")
            
            return ScholarSearchResult(
                query=query,
                total_results=len(articles),
                pages_searched=pages_searched,
                articles=articles
            )
        
        finally:
            await page.close()


@mcp.tool()
async def search_google_scholar(
    query: str,
    max_pages: int = 1,
    results_per_page: int = 10
) -> Dict[str, Any]:
    """
    Search Google Scholar for academic articles and papers.
    
    This tool uses browser automation to search Google Scholar and retrieve
    article information including titles, authors, citations, and links.
    It can fetch multiple pages of results to provide comprehensive search results.
    
    Args:
        query: The search query (e.g., "machine learning", "climate change")
        max_pages: Maximum number of pages to fetch (1-10, default: 1)
        results_per_page: Results per page - 10 or 20 (default: 10)
    
    Returns:
        A dictionary containing:
        - query: The original search query
        - total_results: Total number of results retrieved
        - pages_searched: Number of pages that were searched
        - articles: List of article dictionaries with details (title, authors, year, venue, citations, snippet, link, pdf_link)
    
    Examples:
        >>> search_google_scholar("deep learning", max_pages=2)
        >>> search_google_scholar("quantum computing applications", max_pages=3, results_per_page=20)
    """
    # Validate parameters
    max_pages = max(1, min(max_pages, 10))  # Limit to 10 pages max
    results_per_page = 10 if results_per_page <= 10 else 20
    
    # Use longer delay for multi-page searches to avoid rate limiting
    delay = 3.0 if max_pages > 1 else 2.0
    
    logger.info(f"Starting Google Scholar search for: '{query}'")
    logger.info(f"Parameters: max_pages={max_pages}, results_per_page={results_per_page}, delay={delay}s")
    
    try:
        async with ScholarScraper() as scraper:
            result = await scraper.search(
                query=query,
                max_pages=max_pages,
                results_per_page=results_per_page,
                delay_between_pages=delay
            )
            
            # Convert to dictionary for JSON serialization
            result_dict = result.model_dump()
            
            logger.info(f"Search completed: {result.total_results} results from {result.pages_searched} pages")
            return result_dict
    
    except Exception as e:
        logger.error(f"Error during search: {e}")
        return {
            "error": str(e),
            "query": query,
            "total_results": 0,
            "pages_searched": 0,
            "articles": []
        }


@mcp.tool()
async def get_article_details(article_title: str, max_results: int = 5) -> Dict[str, Any]:
    """
    Search for a specific article by title and get detailed information.
    
    This is useful when you need to find detailed information about a specific paper.
    
    Args:
        article_title: The title of the article to search for
        max_results: Maximum number of matching results to return (1-10, default: 5)
    
    Returns:
        A dictionary containing matching articles with their details
    """
    max_results = max(1, min(max_results, 10))
    
    # Search for the exact title in quotes for better matching
    quoted_query = f'"{article_title}"'
    
    logger.info(f"Searching for article: '{article_title}'")
    
    try:
        async with ScholarScraper() as scraper:
            result = await scraper.search(
                query=quoted_query,
                max_pages=1,
                results_per_page=max_results,
                delay_between_pages=1.0
            )
            
            result_dict = result.model_dump()
            logger.info(f"Found {result.total_results} matching articles")
            return result_dict
    
    except Exception as e:
        logger.error(f"Error searching for article: {e}")
        return {
            "error": str(e),
            "query": quoted_query,
            "total_results": 0,
            "pages_searched": 0,
            "articles": []
        }


if __name__ == "__main__":
    # Run the MCP server with stdio transport
    mcp.run(transport="stdio")
