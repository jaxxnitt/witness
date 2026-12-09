package com.acme.orders.web;

import com.acme.orders.model.Order;
import com.acme.orders.repo.OrderRepository;
import com.acme.orders.service.OrderService;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.PostMapping;
import org.springframework.web.bind.annotation.RequestBody;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class OrderController {
    public record CreateOrder(String customerId, long amountCents, String cardToken, String idempotencyKey) { }

    private final OrderService orders;
    private final OrderRepository repository;

    public OrderController(OrderService orders, OrderRepository repository) {
        this.orders = orders;
        this.repository = repository;
    }

    @PostMapping("/orders")
    public String create(@RequestBody CreateOrder body) {
        Order created = orders.placeOrder(body.customerId(), body.amountCents(), body.cardToken(), body.idempotencyKey());
        return created.getId();
    }

    @GetMapping("/orders/{id}/status")
    public String status(@PathVariable("id") String id) {
        return repository.findById(id).map(o -> o.getStatus().name()).orElse("NOT_FOUND");
    }
}
