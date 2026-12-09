package com.acme.orders.repo;

import com.acme.orders.model.Order;
import java.util.Optional;

public interface OrderRepository {
    Order save(Order order);
    Optional<Order> findById(String id);
    Optional<Order> findByIdempotencyKey(String key);
}
