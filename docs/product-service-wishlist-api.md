# Product and Service wishlist API

For the mobile and web developers. Same pattern as the training and event wishlists. The wishlist routes need the signed-in customer's Bearer token: without one they answer `401`.

| Method and path | What it does |
|---|---|
| `GET /api/v1/products/my/wishlist` | the products I saved, newest first |
| `POST /api/v1/products/{product_id}/wishlist` | save a product. No body |
| `DELETE /api/v1/products/{product_id}/wishlist` | remove it |
| `GET /api/v1/services/my/wishlist` | the services I saved, newest first |
| `POST /api/v1/services/{service_id}/wishlist` | save a service. No body |
| `DELETE /api/v1/services/{service_id}/wishlist` | remove it |

## `is_wishlisted`

Every item of `GET /products`, `GET /services`, `GET /search/products` and `GET /search/services`, and `GET /products/{id}` and `GET /services/{id}`, has `is_wishlisted`: `true` when the signed-in caller saved it, always `false` without a token. **Send the Bearer token on these calls**, or every heart shows as empty.

## Save

`201` the first time, **`200` with the same body when it was already saved** (never a duplicate). `404 {"detail": "Product not found"}` (or `"Service not found"`) when the item does not exist or was deleted.

```json
{
  "id": "6c1f…", "product_id": "b0e2…", "title": "Yoga Mat Pro",
  "primary_image": "https://cdn.example.com/products/mat.jpg",
  "price": "49.99", "currency": "USD", "average_rating": 4.5, "reviews_count": 2,
  "added_at": "2026-12-21T08:30:00Z", "enterprise_name": "Spin Health", "status": "active"
}
```

A service is the same with `service_id` in place of `product_id`.

## List

`200` with an array of the same objects, newest saved first, `[]` when there are none. Not paginated, like the event and training wishlists. A deleted item is left out.

## Remove

Always `200 {"ok": true, "is_wishlisted": false}`, also when the item was not saved.

## Field notes

- `price` is **text** (`"49.99"`), like the event and training wishlists. The product and service APIs return the price as a number. It is the base price: `sale_price` and `display_currency` conversion are not part of the wishlist card.
- `primary_image` is the item's first picture, `null` when it has none.
- `average_rating` is the mean of the approved reviews, `null` when there are none: show "No ratings yet", not 0.
- `status` is the item's own status. An inactive or draft item stays in the list; the app should show it as unavailable. For a **product** like this, `GET /products/{id}` is a 404 for buyers and it cannot be added to the cart.
- Migration: `s8d3f6b1c4a9` (tables `product_wishlist_items` and `service_wishlist_items`).
