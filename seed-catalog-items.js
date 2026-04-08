const createdAt = new Date();

const shop = db.Shops.findOne({ shopType: "primary" });

if (!shop) {
  throw new Error("Primary shop not found. Seed the shop first.");
}

const imageUrl = "http://localhost:4000/src/product_image.png";

const items = [
  {
    _id: "catalog-item-northline-shell",
    shopId: shop._id,
    createdAt,
    updatedAt: createdAt,
    product: {
      _id: "catalog-product-northline-shell",
      productId: "product-northline-shell",
      shopId: shop._id,
      title: "Northline Shell Jacket",
      slug: "northline-shell-jacket",
      description: "Lightweight outer layer with a clean silhouette and weather-ready finish.",
      pageTitle: "Northline Shell Jacket",
      metaDescription: "Lightweight shell jacket placeholder product",
      productType: "outerwear",
      vendor: "Northline",
      isVisible: true,
      isBackorder: false,
      isLowQuantity: false,
      isSoldOut: false,
      minOrderQuantity: 1,
      originCountry: "US",
      pricing: {
        USD: {
          compareAtPrice: 148,
          displayPrice: "$128.00",
          maxPrice: 128,
          minPrice: 128,
          price: 128
        }
      },
      media: [
        {
          priority: 1,
          productId: "product-northline-shell",
          variantId: null,
          URLs: {
            thumbnail: imageUrl,
            small: imageUrl,
            medium: imageUrl,
            large: imageUrl,
            original: imageUrl
          }
        }
      ],
      primaryImage: {
        priority: 1,
        productId: "product-northline-shell",
        variantId: null,
        URLs: {
          thumbnail: imageUrl,
          small: imageUrl,
          medium: imageUrl,
          large: imageUrl,
          original: imageUrl
        }
      },
      supportedFulfillmentTypes: ["shipping"],
      tagIds: [],
      variants: [],
      metafields: [],
      socialMetadata: [],
      parcel: {
        containers: "box",
        length: 12,
        width: 10,
        height: 4,
        weight: 2
      },
      createdAt,
      updatedAt: createdAt,
      type: "product-simple"
    }
  },
  {
    _id: "catalog-item-aero-runner",
    shopId: shop._id,
    createdAt,
    updatedAt: createdAt,
    product: {
      _id: "catalog-product-aero-runner",
      productId: "product-aero-runner",
      shopId: shop._id,
      title: "Aero Runner",
      slug: "aero-runner",
      description: "Everyday training shoe placeholder for the first storefront pass.",
      pageTitle: "Aero Runner",
      metaDescription: "Simple seeded running shoe product",
      productType: "footwear",
      vendor: "Northline",
      isVisible: true,
      isBackorder: false,
      isLowQuantity: false,
      isSoldOut: false,
      minOrderQuantity: 1,
      originCountry: "US",
      pricing: {
        USD: {
          compareAtPrice: 110,
          displayPrice: "$92.00",
          maxPrice: 92,
          minPrice: 92,
          price: 92
        }
      },
      media: [
        {
          priority: 1,
          productId: "product-aero-runner",
          variantId: null,
          URLs: {
            thumbnail: imageUrl,
            small: imageUrl,
            medium: imageUrl,
            large: imageUrl,
            original: imageUrl
          }
        }
      ],
      primaryImage: {
        priority: 1,
        productId: "product-aero-runner",
        variantId: null,
        URLs: {
          thumbnail: imageUrl,
          small: imageUrl,
          medium: imageUrl,
          large: imageUrl,
          original: imageUrl
        }
      },
      supportedFulfillmentTypes: ["shipping"],
      tagIds: [],
      variants: [],
      metafields: [],
      socialMetadata: [],
      parcel: {
        containers: "box",
        length: 14,
        width: 8,
        height: 5,
        weight: 1
      },
      createdAt,
      updatedAt: createdAt,
      type: "product-simple"
    }
  },
  {
    _id: "catalog-item-transit-pack",
    shopId: shop._id,
    createdAt,
    updatedAt: createdAt,
    product: {
      _id: "catalog-product-transit-pack",
      productId: "product-transit-pack",
      shopId: shop._id,
      title: "Transit Day Pack",
      slug: "transit-day-pack",
      description: "Compact daily carry bag with enough structure to make the grid feel real.",
      pageTitle: "Transit Day Pack",
      metaDescription: "Simple seeded day pack product",
      productType: "bags",
      vendor: "Northline",
      isVisible: true,
      isBackorder: false,
      isLowQuantity: false,
      isSoldOut: false,
      minOrderQuantity: 1,
      originCountry: "US",
      pricing: {
        USD: {
          compareAtPrice: 90,
          displayPrice: "$74.00",
          maxPrice: 74,
          minPrice: 74,
          price: 74
        }
      },
      media: [
        {
          priority: 1,
          productId: "product-transit-pack",
          variantId: null,
          URLs: {
            thumbnail: imageUrl,
            small: imageUrl,
            medium: imageUrl,
            large: imageUrl,
            original: imageUrl
          }
        }
      ],
      primaryImage: {
        priority: 1,
        productId: "product-transit-pack",
        variantId: null,
        URLs: {
          thumbnail: imageUrl,
          small: imageUrl,
          medium: imageUrl,
          large: imageUrl,
          original: imageUrl
        }
      },
      supportedFulfillmentTypes: ["shipping"],
      tagIds: [],
      variants: [],
      metafields: [],
      socialMetadata: [],
      parcel: {
        containers: "box",
        length: 18,
        width: 12,
        height: 6,
        weight: 2
      },
      createdAt,
      updatedAt: createdAt,
      type: "product-simple"
    }
  }
];

items.forEach((item) => {
  db.Catalog.updateOne(
    { _id: item._id },
    { $set: item },
    { upsert: true }
  );
});

printjson({ upsertedCatalogItems: items.map((item) => item._id) });