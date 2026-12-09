package com.acme.orders.model;

public record ChargeRequest(String orderId, long amountCents, String cardToken) { }
