const createdAt = new Date();

const shop = {
  _id: "hackaton-x-primary-shop",
  shopType: "primary",
  active: true,
  status: "active",
  name: "Northline Outfitters",
  slug: "northline-outfitters",
  description: "Minimal local shop seeded for the Hackaton X storefront.",
  allowGuestCheckout: true,
  merchantShops: [
    {
      _id: "hackaton-x-primary-shop",
      slug: "northline-outfitters",
      name: "Northline Outfitters"
    }
  ],
  addressBook: [],
  domains: ["localhost"],
  emails: [
    {
      address: "shop@example.com",
      verified: true,
      provides: "support"
    }
  ],
  defaultPaymentMethod: "none",
  currency: "USD",
  currencies: {},
  locales: { continents: {}, countries: {} },
  language: "en",
  languages: [],
  public: "public",
  timezone: "UTC",
  baseUOL: "cm",
  unitsOfLength: [],
  baseUOM: "kg",
  unitsOfMeasure: [],
  metafields: [],
  defaultSellerRoles: [],
  defaultParcelSize: {
    weight: 500,
    height: 10,
    length: 10,
    width: 10
  },
  theme: {
    themeId: "default",
    styles: ""
  },
  brandAssets: [],
  paymentMethods: [],
  availablePaymentMethods: [],
  workflow: {
    status: "active",
    workflow: []
  },
  shopLogoUrls: {
    primaryShopLogoUrl: ""
  },
  storefrontUrls: {
    storefrontHomeUrl: "http://localhost:4000",
    storefrontLoginUrl: "http://localhost:4000/login",
    storefrontOrderUrl: "http://localhost:4000/orders/:orderReferenceId",
    storefrontOrdersUrl: "http://localhost:4000/orders",
    storefrontAccountProfileUrl: "http://localhost:4000/account/:accountId"
  },
  allowCustomUserLocale: true,
  orderStatusLabels: {},
  createdAt,
  updatedAt: createdAt
};

const existing = db.Shops.findOne({ shopType: "primary" });

if (existing) {
  db.Shops.updateOne(
    { _id: existing._id },
    {
      $set: {
        name: shop.name,
        slug: shop.slug,
        description: shop.description,
        storefrontUrls: shop.storefrontUrls,
        updatedAt: new Date()
      }
    }
  );
  printjson({ updated: existing._id });
} else {
  db.Shops.insertOne(shop);
  printjson({ inserted: shop._id });
}