package com.acme.orders.web;

import com.acme.orders.model.Order;
import com.acme.orders.service.OrderService;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {
    public record CreateOrder(String customerId, long amountCents, String cardToken, String idempotencyKey) { }

    private final OrderService orders;

    public OrderController(OrderService orders) {
        this.orders = orders;
    }

    @PostMapping("/orders")
    public String create(@RequestBody CreateOrder body) {
        Order o = orders.placeOrder(body.customerId(), body.amountCents(), body.cardToken(), body.idempotencyKey());
        return o.getId();
    }
}
