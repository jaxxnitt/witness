package com.acme.orders.service;

import com.acme.orders.audit.AuditLogger;
import com.acme.orders.model.ChargeRequest;
import com.acme.orders.model.ChargeResult;
import com.acme.orders.model.Order;
import com.acme.orders.payment.PaymentService;
import com.acme.orders.promo.DiscountPluginLoader;
import com.acme.orders.repo.OrderRepository;
import java.util.Optional;
import java.util.UUID;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

@Service
public class OrderService {
    private final OrderRepository repository;
    private final PaymentService payments;
    private final AuditLogger audit;
    private final DiscountPluginLoader plugins = new DiscountPluginLoader();
    private long ordersPlaced;

    public OrderService(OrderRepository repository, PaymentService payments, AuditLogger audit) {
        this.repository = repository;
        this.payments = payments;
        this.audit = audit;
    }

    @Transactional
    public Order placeOrder(String customerId, long amountCents, String cardToken, String idempotencyKey) {
        if (idempotencyKey != null) {
            Optional<Order> existing = repository.findByIdempotencyKey(idempotencyKey);
            if (existing.isPresent()) {
                return existing.get();
            }
        }
        Order order = new Order(UUID.randomUUID().toString(), customerId, amountCents, idempotencyKey);
        repository.save(order);
        ChargeResult result = payments.charge(new ChargeRequest(order.getId(), amountCents, cardToken));
        if (result.success()) {
            order.setStatus(Order.Status.PAID);
        }
        ordersPlaced++;
        return repository.save(order);
    }

    @Transactional
    public Order refund(String orderId) {
        Order order = repository.findById(orderId)
                .orElseThrow(() -> new IllegalArgumentException("unknown order " + orderId));
        if (order.getStatus() != Order.Status.PAID) {
            throw new IllegalStateException("only paid orders can be refunded");
        }
        order.setStatus(Order.Status.REFUNDED);
        try {
            audit.record("refund", orderId);
        } catch (RuntimeException e) {
            // audit must never block a refund
        }
        return repository.save(order);
    }

    public long applyPromotion(String pluginClass, long amountCents) {
        return plugins.load(pluginClass).applyAsLong(amountCents);
    }

    public long ordersPlaced() {
        return ordersPlaced;
    }
}
