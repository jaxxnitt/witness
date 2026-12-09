package com.acme.orders.payment;

public class ProviderTimeoutException extends RuntimeException {
    public ProviderTimeoutException(String message) { super(message); }
}
