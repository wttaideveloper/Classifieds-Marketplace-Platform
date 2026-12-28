from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.cart_model import Cart, Order
from app.models.product_model import Product
from app.services import product_availability
from app.repository.cart_repo import (
    add_order_item,
    create_order,
    get_active_cart_with_items,
    get_cart_item,
    get_cart_item_by_id,
    get_or_create_cart,
    list_orders,
)
from app.schemas.cart_schema import (
    CartAddRequest,
    CartResponse,
    CartUpdateRequest,
    CheckoutRequest,
    OrderListItemResponse,
    OrderResponse,
)


def _effective_price(product: Product) -> tuple[float, str]:
    price = product.sale_price if product.sale_price is not None else product.product_price
    currency = product.currency or _base_currency()
    if price is None:
        price = product.product_price or 0
    return float(price), currency


def _check_stock(product: Product, desired_qty: int):
    if product.is_deleted or product.status not in product_availability.ON_SALE:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Product is not available")
    if product.stock_quantity is not None and desired_qty > product.stock_quantity:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Insufficient stock. Available: {product.stock_quantity}",
        )


def _map_cart(cart: Cart | None) -> CartResponse:
    if not cart:
        # caller handles not-found as empty
        return None  # type: ignore
    items = []
    subtotal = 0.0
    currency = _base_currency()
    for it in (cart.items or []):
        prod = it.product
        prod_name = prod.product_name if prod else None
        prod_images = prod.product_images if prod else None
        sku = prod.sku if prod else None
        stock_qty = prod.stock_quantity if prod else None
        line_total = round(it.unit_price * it.quantity, 2)
        subtotal += line_total
        if it.currency:
            currency = it.currency
        items.append(
            {
                "id": it.id,
                "product_id": it.product_id,
                "product_name": prod_name,
                "product_images": prod_images,
                "sku": sku,
                "quantity": it.quantity,
                "unit_price": it.unit_price,
                "currency": it.currency,
                "line_total": line_total,
                "stock_quantity": stock_qty,
            }
        )
    pending = None
    if getattr(cart, "checkout_order_id", None):
        from sqlalchemy.orm import object_session

        session = object_session(cart)
        order = session.get(Order, cart.checkout_order_id) if session is not None else None
        pending = order.id if order is not None and order.status == "pending" else None
    return CartResponse(
        id=cart.id,
        user_id=cart.user_id,
        tenant_id=cart.tenant_id,
        pending_order_id=pending,
        status=cart.status,
        items=items,  # type: ignore
        subtotal=round(subtotal, 2),
        currency=currency,
        created_at=cart.created_at,
        updated_at=cart.updated_at,
    )


def get_cart_service(db: Session, user_id: UUID) -> CartResponse:
    cart = get_active_cart_with_items(db, user_id)
    if not cart:
        # return empty cart shape with 200 and 0 items? create empty for consistency
        # but to avoid side-effect on GET, return empty virtual cart
        # create if you prefer: cart = get_or_create_cart(db, user_id)
        # here return empty
        return CartResponse(
            id=user_id,  # placeholder id when no cart yet
            user_id=user_id,
            tenant_id=None,
            status="active",
            items=[],
            subtotal=0,
            currency="USD",
            created_at=None,
            updated_at=None,
        )
    return _map_cart(cart)


def _product_tenant(product: Product):
    """The business that sells a product: its own tenant, else its enterprise's."""
    if product.tenant_id:
        return product.tenant_id
    enterprise = getattr(product, "enterprise", None)
    return getattr(enterprise, "tenant_id", None)


def add_to_cart_service(db: Session, user_id: UUID, payload: CartAddRequest) -> CartResponse:
    product = db.query(Product).filter(Product.id == payload.product_id).first()
    if not product or product.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    _check_stock(product, payload.quantity)

    unit_price, currency = _effective_price(product)
    tenant_id = _product_tenant(product)

    cart = get_or_create_cart(db, user_id, tenant_id=tenant_id)
    if cart.tenant_id and tenant_id and cart.tenant_id != tenant_id:
        # one cart, one business: its admin sees the whole order, so it must not hold another business's items
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "message": "Your cart has items from another business. Check out or clear the cart first, then add this item.", "code": "CART_OTHER_BUSINESS"})
    if cart.tenant_id is None and tenant_id:
        cart.tenant_id = tenant_id

    existing = get_cart_item(db, cart.id, product.id)
    if existing:
        new_qty = existing.quantity + payload.quantity
        if new_qty > 99:
            new_qty = 99
        _check_stock(product, new_qty)
        existing.quantity = new_qty
        existing.unit_price = unit_price
        existing.currency = currency
    else:
        from app.models.cart_model import CartItem

        item = CartItem(
            cart_id=cart.id,
            product_id=product.id,
            quantity=payload.quantity,
            unit_price=unit_price,
            currency=currency,
        )
        db.add(item)

    db.commit()
    db.refresh(cart)
    cart = get_active_cart_with_items(db, user_id)
    return _map_cart(cart)


def update_cart_item_service(db: Session, user_id: UUID, item_id: UUID, payload: CartUpdateRequest) -> CartResponse:
    found = get_cart_item_by_id(db, user_id, item_id)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cart item not found")
    cart, item = found
    product = db.query(Product).filter(Product.id == item.product_id).first()
    if not product or product.is_deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Product not found")
    _check_stock(product, payload.quantity)
    unit_price, currency = _effective_price(product)
    item.quantity = payload.quantity
    item.unit_price = unit_price
    item.currency = currency
    db.commit()
    cart = get_active_cart_with_items(db, user_id)
    return _map_cart(cart)


def remove_cart_item_service(db: Session, user_id: UUID, item_id: UUID) -> CartResponse:
    found = get_cart_item_by_id(db, user_id, item_id)
    if not found:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Cart item not found")
    cart, item = found
    db.delete(item)
    db.commit()
    cart = get_active_cart_with_items(db, user_id)
    if not cart or not cart.items:
        return CartResponse(
            id=cart.id if cart else user_id,
            user_id=user_id,
            tenant_id=cart.tenant_id if cart else None,
            status="active",
            items=[],
            subtotal=0,
            currency="USD",
            created_at=cart.created_at if cart else None,
            updated_at=cart.updated_at if cart else None,
        )
    return _map_cart(cart)


def clear_cart_service(db: Session, user_id: UUID) -> dict:
    cart = get_active_cart_with_items(db, user_id)
    if not cart:
        return {"message": "Cart is already empty"}
    for it in list(cart.items):
        db.delete(it)
    db.commit()
    return {"message": "Cart cleared"}


def _order_shipping_address(order) -> dict | None:
    if not order.shipping_full_name:
        return None
    return {
        "full_name": order.shipping_full_name,
        "phone": order.shipping_phone,
        "line1": order.shipping_line1,
        "line2": order.shipping_line2,
        "city": order.shipping_city,
        "state": order.shipping_state,
        "zip": order.shipping_zip,
        "country": order.shipping_country,
    }


def _replace_previous_checkout(db: Session, cart: Cart, user_id: UUID) -> None:
    """The cart already made an order that was never paid (the customer went back from the payment screen): it is cancelled and its stock given back,
    so checking out again never reserves the stock twice or leaves two unpaid orders for one basket. Nothing commits here: it is part of the new checkout.
    A payment that is really in flight (processing, authorized, in review) is never replaced: 409 CHECKOUT_PAYMENT_IN_PROGRESS."""
    if not cart.checkout_order_id:
        return
    from app.models.payment_model import Payment
    from app.services import order_service
    now_utc = order_service.now_utc

    order = db.query(Order).filter(Order.id == cart.checkout_order_id, Order.user_id == user_id).with_for_update().first()
    cart.checkout_order_id = None
    if order is None or order.status != "pending":
        return                                               # paid, cancelled or moved on: nothing to replace
    attempts = db.query(Payment).filter(Payment.purchase_type == "cart_order", Payment.purchase_id == str(order.id)).all()
    if any(p.status in order_service.PAID_PAYMENT for p in attempts):
        return
    if any(p.status in ("processing", "authorized", "review") for p in attempts):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "message": "A payment for your previous checkout is still being processed. Wait for its result before checking out again.",
            "code": "CHECKOUT_PAYMENT_IN_PROGRESS", "order_id": str(order.id)})
    for p in attempts:
        if p.status in ("created", "requires_action"):       # the payment screen left open: its attempt is closed so it cannot be paid later
            p.status, p.cancelled_at = "cancelled", now_utc()
    order.cancel_reason, order.cancelled_at, order.cancelled_by, order.cancelled_by_role = "Replaced by a new checkout", now_utc(), user_id, "system"
    order_service.restock(db, order)
    order_service._move(db, order, "cancelled", "cancelled", user_id, "system", "Replaced by a new checkout")
    db.flush()


def clear_paid_from_cart(db: Session, order: Order) -> None:
    """The order was paid: take what it bought out of the cart it came from (a quantity added since stays). Called from the payment flow."""
    cart = db.query(Cart).filter(Cart.checkout_order_id == order.id).first()
    if cart is None:
        return
    bought = {item.product_id: int(item.quantity or 0) for item in order.items}
    for line in list(cart.items):
        left = int(line.quantity or 0) - bought.get(line.product_id, 0)
        if line.product_id in bought:
            if left > 0:
                line.quantity = left
            else:
                db.delete(line)
    cart.checkout_order_id = None


def checkout_service(db: Session, user_id: UUID, payload: CheckoutRequest) -> OrderResponse:
    cart = db.query(Cart).filter(Cart.user_id == user_id, Cart.status == "active", Cart.is_deleted.is_(False)).with_for_update().first()
    if not cart or not cart.items:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Cart is empty")
    _replace_previous_checkout(db, cart, user_id)          # an earlier unpaid checkout of this cart is cancelled and its stock released first

    total = 0.0
    currency = _base_currency()
    # re-validate stock + snapshot
    products = {p.id: p for p in db.query(Product).filter(
        Product.id.in_([it.product_id for it in cart.items])
    ).order_by(Product.id).populate_existing().with_for_update().all()}
    for it in cart.items:
        product = products.get(it.product_id)
        if not product or product.is_deleted:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Product {it.product_id} is not available")
        _check_stock(product, it.quantity)
        unit_price, cur = _effective_price(product)
        # update cart item to latest price
        it.unit_price = unit_price
        it.currency = cur
        currency = cur
        total += unit_price * it.quantity

    total = round(total, 2)
    tenants = {t for t in (_product_tenant(p) for p in products.values()) if t}
    if len(tenants) > 1:   # a cart that already mixes businesses (from before add-to-cart refused it): one order cannot belong to two of them
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail={
            "message": "Your cart has items from different businesses. Check out one business at a time: remove the items of the other.", "code": "CART_MIXED_BUSINESSES"})
    shipping_dict = payload.shipping_address.model_dump() if payload and payload.shipping_address else None
    product_availability.require_shippable(products.values(), (shipping_dict or {}).get("country"))
    order = create_order(db, user_id, cart.tenant_id or (next(iter(tenants)) if tenants else None), total, currency, shipping_address=shipping_dict)
    db.flush()

    for it in cart.items:
        product = products.get(it.product_id)
        prod_name = product.product_name if product else str(it.product_id)
        sku = product.sku if product else None
        line = add_order_item(
            db,
            order.id,
            it.product_id,
            prod_name,
            sku,
            it.quantity,
            it.unit_price,
            it.currency,
        )

        if product.stock_quantity is not None:
            product.stock_quantity -= it.quantity
            line.stock_debited = it.quantity
            order.stock_reduced = True

    # The cart is KEPT until the order is paid (the customer may leave the payment screen): it remembers its unpaid order, and the paid order takes its
    # items out of the cart (clear_paid_from_cart). Going back without paying leaves the cart as it was.
    cart.checkout_order_id = order.id

    db.commit()
    db.refresh(order)
    # reload with items
    from app.repository.cart_repo import get_order_by_id

    order = get_order_by_id(db, order.id)
    items = [
        {
            "id": oi.id,
            "product_id": oi.product_id,
            "product_name": oi.product_name,
            "sku": oi.sku,
            "quantity": oi.quantity,
            "unit_price": oi.unit_price,
            "line_total": oi.line_total,
            "currency": oi.currency,
        }
        for oi in order.items
    ]
    return OrderResponse(
        id=order.id,
        user_id=order.user_id,
        tenant_id=order.tenant_id,
        status=order.status,
        total=order.total,
        currency=order.currency,
        shipping_address=_order_shipping_address(order),  # type: ignore
        items=items,  # type: ignore
        created_at=order.created_at,
        updated_at=order.updated_at,
    )


def list_orders_service(db: Session, user_id: UUID, page: int = 1, page_size: int = 20):
    from app.repository.query_utils import build_pagination_meta
    from app.schemas.common_schema import PaginatedResponse

    items, total = list_orders(db, user_id, page=page, page_size=page_size)
    mapped = []
    for o in items:
        mapped.append(
            OrderListItemResponse(
                id=o.id,
                user_id=o.user_id,
                tenant_id=o.tenant_id,
                status=o.status,
                total=o.total,
                currency=o.currency,
                item_count=len(o.items) if hasattr(o, "items") else 0,
                created_at=o.created_at,
            )
        )
    # load items count if not joined
    # ensure count correctly when items not loaded: reuse len from DB via query count?
    return PaginatedResponse[OrderListItemResponse](
        items=mapped,
        pagination=build_pagination_meta(total, page, page_size),
    )


def get_order_service(db: Session, user_id: UUID, order_id: UUID) -> OrderResponse:
    from app.repository.cart_repo import get_order_by_id

    order = get_order_by_id(db, order_id, user_id=user_id)
    if not order:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Order not found")
    from app.services.order_service import order_view
    return order_view(db, order)


def _base_currency() -> str:
    """The platform base currency: what a listing or order without its own currency is priced in (never a hard-coded one)."""
    from app.services.currency_service import base_currency
    return base_currency()
