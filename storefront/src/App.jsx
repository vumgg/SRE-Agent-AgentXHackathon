import { useEffect, useState, useMemo } from "react";
import productImage from "./product_image.png";

const placeholderProducts = [
  {
    id: "placeholder-shell-jacket",
    name: "Northline Shell Jacket",
    slug: "northline-shell-jacket",
    price: "$128.00",
    priceRaw: 128,
    description: "Lightweight outer layer with a clean silhouette and weather-ready finish.",
    image: productImage,
    category: "Jackets"
  },
  {
    id: "placeholder-runner",
    name: "Aero Runner",
    slug: "aero-runner",
    price: "$92.00",
    priceRaw: 92,
    description: "Everyday training shoe built for comfort and performance.",
    image: productImage,
    category: "Footwear"
  },
  {
    id: "placeholder-pack",
    name: "Transit Day Pack",
    slug: "transit-day-pack",
    price: "$74.00",
    priceRaw: 74,
    description: "Compact daily carry bag with organized structure and durable materials.",
    image: productImage,
    category: "Bags"
  }
];

function parsePrice(displayPrice) {
  if (!displayPrice) return 0;
  const n = parseFloat(displayPrice.replace(/[^0-9.]/g, ""));
  return isNaN(n) ? 0 : n;
}

const catalogQuery = `
  query CatalogItems($shopIds: [ID]!, $first: ConnectionLimitInt) {
    catalogItems(shopIds: $shopIds, first: $first) {
      nodes {
        ... on CatalogItemProduct {
          product {
            title
            slug
            description
            pricing {
              displayPrice
            }
            primaryImage {
              URLs {
                small
                medium
                large
              }
            }
            tagIds
          }
        }
      }
    }
  }
`;

const statusQuery = `
  query StorefrontStatus {
    ping
    primaryShop {
      _id
      name
      description
      slug
    }
  }
`;

async function fetchStorefrontStatus() {
  const response = await fetch("/graphql", {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({ query: statusQuery })
  });

  if (!response.ok) {
    throw new Error(`Request failed with status ${response.status}`);
  }

  const payload = await response.json();

  if (payload.errors?.length) {
    throw new Error(payload.errors[0].message);
  }

  return payload.data;
}

async function fetchCatalog(shopId) {
  const response = await fetch("/graphql", {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      query: catalogQuery,
      variables: {
        shopIds: [shopId],
        first: 12
      }
    })
  });

  if (!response.ok) {
    throw new Error(`Catalog request failed with status ${response.status}`);
  }

  const payload = await response.json();

  if (payload.errors?.length) {
    throw new Error(payload.errors[0].message);
  }

  return payload.data?.catalogItems?.nodes || [];
}

export default function App() {
  const [state, setState] = useState({
    loading: true,
    error: "",
    shop: null,
    products: placeholderProducts,
    usingFallbackProducts: true
  });
  const [cart, setCart] = useState([]);
  const [cartOpen, setCartOpen] = useState(false);
  const [search, setSearch] = useState("");
  const [activeCategory, setActiveCategory] = useState("All");

  async function load() {
    setState((current) => ({ ...current, loading: true, error: "" }));

    try {
      const data = await fetchStorefrontStatus();
      let products = placeholderProducts;
      let usingFallbackProducts = true;

      if (data?.primaryShop?._id) {
        const catalogNodes = await fetchCatalog(data.primaryShop._id);
        const liveProducts = catalogNodes
          .map((node) => node?.product)
          .filter(Boolean)
          .map((product) => {
            const displayPrice = product.pricing?.[0]?.displayPrice || "Price unavailable";
            return {
              id: product.slug,
              name: product.title,
              slug: product.slug,
              price: displayPrice,
              priceRaw: parsePrice(displayPrice),
              description: product.description || "No description available.",
              image:
                product.primaryImage?.URLs?.large ||
                product.primaryImage?.URLs?.medium ||
                product.primaryImage?.URLs?.small ||
                productImage,
              category: "Products"
            };
          });

        if (liveProducts.length > 0) {
          products = liveProducts;
          usingFallbackProducts = false;
        }
      }

      setState({
        loading: false,
        error: "",
        shop: data?.primaryShop || null,
        products,
        usingFallbackProducts
      });
    } catch (error) {
      setState({
        loading: false,
        error: error instanceof Error ? error.message : "Unknown API error",
        shop: null,
        products: placeholderProducts,
        usingFallbackProducts: true
      });
    }
  }

  useEffect(() => {
    load();
  }, []);

  const categories = useMemo(() => {
    const cats = new Set(state.products.map((p) => p.category).filter(Boolean));
    return ["All", ...cats];
  }, [state.products]);

  const filtered = useMemo(() => {
    return state.products.filter((p) => {
      const matchCat = activeCategory === "All" || p.category === activeCategory;
      const matchSearch = !search || p.name.toLowerCase().includes(search.toLowerCase());
      return matchCat && matchSearch;
    });
  }, [state.products, activeCategory, search]);

  function addToCart(product) {
    setCart((prev) => {
      const existing = prev.find((i) => i.id === product.id);
      if (existing) {
        return prev.map((i) => (i.id === product.id ? { ...i, qty: i.qty + 1 } : i));
      }
      return [...prev, { ...product, qty: 1 }];
    });
  }

  function removeFromCart(id) {
    setCart((prev) => prev.filter((i) => i.id !== id));
  }

  function updateQty(id, delta) {
    setCart((prev) =>
      prev
        .map((i) => (i.id === id ? { ...i, qty: i.qty + delta } : i))
        .filter((i) => i.qty > 0)
    );
  }

  const cartTotal = cart.reduce((sum, i) => sum + i.priceRaw * i.qty, 0);
  const cartCount = cart.reduce((sum, i) => sum + i.qty, 0);
  const shopName = state.shop?.name || "Hackaton X Store";

  return (
    <div className="store-root">
      {/* ── Header ── */}
      <header className="store-header">
        <div className="store-logo">
          <span className="logo-eyebrow">Hackaton X</span>
          <span className="logo-name">{shopName}</span>
        </div>
        <div className="header-search">
          <input
            type="search"
            placeholder="Search products…"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
        </div>
        <button className="cart-btn" type="button" onClick={() => setCartOpen(true)}>
          <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><circle cx="9" cy="21" r="1"/><circle cx="20" cy="21" r="1"/><path d="M1 1h4l2.68 13.39a2 2 0 0 0 2 1.61h9.72a2 2 0 0 0 2-1.61L23 6H6"/></svg>
          Cart
          {cartCount > 0 && <span className="cart-badge">{cartCount}</span>}
        </button>
      </header>

      {/* ── Body ── */}
      <div className="store-body">
        {/* Sidebar */}
        <aside className="store-sidebar">
          <p className="sidebar-section-label">Categories</p>
          <ul className="category-list">
            {categories.map((cat) => (
              <li key={cat}>
                <button
                  type="button"
                  className={`category-btn${activeCategory === cat ? " active" : ""}`}
                  onClick={() => setActiveCategory(cat)}
                >
                  {cat}
                </button>
              </li>
            ))}
          </ul>

          {state.shop?.description && (
            <div className="sidebar-about">
              <p className="sidebar-section-label">About</p>
              <p className="sidebar-about-text">{state.shop.description}</p>
            </div>
          )}
        </aside>

        {/* Main catalog */}
        <main className="store-main">
          <div className="main-toolbar">
            <h2 className="main-title">
              {activeCategory === "All" ? "All Products" : activeCategory}
            </h2>
            <span className="product-count">
              {state.loading ? "Loading…" : `${filtered.length} item${filtered.length !== 1 ? "s" : ""}`}
            </span>
          </div>

          {state.error && (
            <div className="alert-banner warning">
              {state.error}
              <button type="button" className="retry-link" onClick={load}>Retry</button>
            </div>
          )}

          {!state.loading && filtered.length === 0 && !state.error && (
            <p className="empty-msg">No products match your search.</p>
          )}

          <div className="product-grid">
            {(state.loading ? placeholderProducts : filtered).map((product) => (
              <article className="product-card" key={product.id}>
                <div className="product-image-frame">
                  {product.image ? (
                    <img src={product.image} alt={product.name} className="product-image" />
                  ) : (
                    <div className="product-image-placeholder">
                      <span>{product.name[0]}</span>
                    </div>
                  )}
                  {!state.usingFallbackProducts && (
                    <span className="source-pill live">Live</span>
                  )}
                </div>
                <div className="product-body">
                  <h3 className="product-name">{product.name}</h3>
                  <p className="product-desc">{product.description}</p>
                  <div className="product-footer">
                    <span className="product-price">{product.price}</span>
                    <button
                      type="button"
                      className="add-btn"
                      onClick={() => addToCart(product)}
                      disabled={state.loading}
                    >
                      Add to cart
                    </button>
                  </div>
                </div>
              </article>
            ))}
          </div>
        </main>
      </div>

      {/* ── Cart drawer ── */}
      {cartOpen && (
        <div className="cart-overlay" onClick={() => setCartOpen(false)}>
          <aside className="cart-drawer" onClick={(e) => e.stopPropagation()}>
            <div className="cart-drawer-header">
              <h3>Your Cart</h3>
              <button type="button" className="close-btn" onClick={() => setCartOpen(false)} aria-label="Close cart">×</button>
            </div>

            {cart.length === 0 ? (
              <div className="cart-empty">
                <p>Your cart is empty.</p>
                <button type="button" onClick={() => setCartOpen(false)}>Continue shopping</button>
              </div>
            ) : (
              <>
                <ul className="cart-items">
                  {cart.map((item) => (
                    <li key={item.id} className="cart-item">
                      <img src={item.image} alt={item.name} className="cart-item-img" />
                      <div className="cart-item-info">
                        <span className="cart-item-name">{item.name}</span>
                        <span className="cart-item-price">{item.price}</span>
                        <div className="qty-row">
                          <button type="button" className="qty-btn" onClick={() => updateQty(item.id, -1)}>−</button>
                          <span>{item.qty}</span>
                          <button type="button" className="qty-btn" onClick={() => updateQty(item.id, 1)}>+</button>
                        </div>
                      </div>
                    </li>
                  ))}
                </ul>
                <div className="cart-footer">
                  <div className="cart-total">
                    <span>Total</span>
                    <strong>${cartTotal.toFixed(2)}</strong>
                  </div>
                  <button type="button" className="checkout-btn">Checkout</button>
                </div>
              </>
            )}
          </aside>
        </div>
      )}
    </div>
  );
}