package com.acme.orders;

import com.acme.orders.model.Order;
import com.acme.orders.repo.OrderRepository;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Optional;

public class InMemoryOrderRepository implements OrderRepository {
    public final Map<String, Order> rows = new LinkedHashMap<>();
    public int saves;

    @Override public Order save(Order order) { saves++; rows.put(order.getId(), order); return order; }
    @Override public Optional<Order> findById(String id) { return Optional.ofNullable(rows.get(id)); }
    @Override public Optional<Order> findByIdempotencyKey(String key) {
        return rows.values().stream().filter(o -> key != null && key.equals(o.getIdempotencyKey())).findFirst();
    }
}
