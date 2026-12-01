// SHA-256 and AES-128-CBC for vsv3, from whatever the platform already has.
#include "vsv3.h"

#if (defined(ESP_PLATFORM) || defined(ARDUINO)) && __has_include("mbedtls/aes.h")
// mbedtls 2 and 3 (Arduino core 2.x and 3.x): the classic API, which uses the
// chip's AES and SHA hardware.
#include <cstring>

#include "mbedtls/aes.h"
#include "mbedtls/sha256.h"

namespace vsv3 {
void sha256(const uint8_t* data, size_t len, uint8_t out[32]) { mbedtls_sha256(data, len, out, 0); }

bool aes128_cbc(bool encrypt, const uint8_t key[16], const uint8_t iv[16], const uint8_t* in, size_t len,
                uint8_t* out) {
    mbedtls_aes_context ctx;
    mbedtls_aes_init(&ctx);
    uint8_t iv_copy[16];  // mbedtls advances the IV in place; ours must not change
    memcpy(iv_copy, iv, 16);
    int rc = encrypt ? mbedtls_aes_setkey_enc(&ctx, key, 128) : mbedtls_aes_setkey_dec(&ctx, key, 128);
    if (rc == 0)
        rc = mbedtls_aes_crypt_cbc(&ctx, encrypt ? MBEDTLS_AES_ENCRYPT : MBEDTLS_AES_DECRYPT, len, iv_copy, in, out);
    mbedtls_aes_free(&ctx);
    return rc == 0;
}
}  // namespace vsv3

#elif defined(ESP_PLATFORM) || defined(ARDUINO)
// mbedtls 4 (Arduino core 4.x, which the C6 build uses): the classic headers
// are private there and PSA Crypto is the API. Same hardware underneath.
#include "psa/crypto.h"

namespace vsv3 {
void sha256(const uint8_t* data, size_t len, uint8_t out[32]) {
    size_t n = 0;
    psa_crypto_init();
    psa_hash_compute(PSA_ALG_SHA_256, data, len, out, 32, &n);
}

bool aes128_cbc(bool encrypt, const uint8_t key[16], const uint8_t iv[16], const uint8_t* in, size_t len,
                uint8_t* out) {
    if (psa_crypto_init() != PSA_SUCCESS) return false;
    psa_key_attributes_t attr = PSA_KEY_ATTRIBUTES_INIT;
    psa_set_key_usage_flags(&attr, encrypt ? PSA_KEY_USAGE_ENCRYPT : PSA_KEY_USAGE_DECRYPT);
    psa_set_key_algorithm(&attr, PSA_ALG_CBC_NO_PADDING);
    psa_set_key_type(&attr, PSA_KEY_TYPE_AES);
    psa_set_key_bits(&attr, 128);
    psa_key_id_t id = 0;
    if (psa_import_key(&attr, key, 16, &id) != PSA_SUCCESS) return false;
    psa_cipher_operation_t op = PSA_CIPHER_OPERATION_INIT;
    size_t a = 0, b = 0;
    psa_status_t rc = encrypt ? psa_cipher_encrypt_setup(&op, id, PSA_ALG_CBC_NO_PADDING)
                              : psa_cipher_decrypt_setup(&op, id, PSA_ALG_CBC_NO_PADDING);
    if (rc == PSA_SUCCESS) rc = psa_cipher_set_iv(&op, iv, 16);
    if (rc == PSA_SUCCESS) rc = psa_cipher_update(&op, in, len, out, len, &a);
    if (rc == PSA_SUCCESS) rc = psa_cipher_finish(&op, out + a, len - a, &b);
    if (rc != PSA_SUCCESS) psa_cipher_abort(&op);
    psa_destroy_key(id);
    return rc == PSA_SUCCESS && a + b == len;
}
}  // namespace vsv3

#elif defined(__APPLE__)
#include <CommonCrypto/CommonCryptor.h>
#include <CommonCrypto/CommonDigest.h>

namespace vsv3 {
void sha256(const uint8_t* data, size_t len, uint8_t out[32]) { CC_SHA256(data, static_cast<CC_LONG>(len), out); }

bool aes128_cbc(bool encrypt, const uint8_t key[16], const uint8_t iv[16], const uint8_t* in, size_t len,
                uint8_t* out) {
    size_t moved = 0;
    return CCCrypt(encrypt ? kCCEncrypt : kCCDecrypt, kCCAlgorithmAES128, 0, key, 16, iv, in, len, out, len,
                   &moved) == kCCSuccess && moved == len;
}
}  // namespace vsv3

#else
// Linux host tests: link with -lcrypto.
#include <openssl/evp.h>
#include <openssl/sha.h>

namespace vsv3 {
void sha256(const uint8_t* data, size_t len, uint8_t out[32]) { SHA256(data, len, out); }

bool aes128_cbc(bool encrypt, const uint8_t key[16], const uint8_t iv[16], const uint8_t* in, size_t len,
                uint8_t* out) {
    EVP_CIPHER_CTX* ctx = EVP_CIPHER_CTX_new();
    int a = 0, b = 0;
    bool ok = EVP_CipherInit_ex(ctx, EVP_aes_128_cbc(), nullptr, key, iv, encrypt ? 1 : 0) == 1 &&
              EVP_CIPHER_CTX_set_padding(ctx, 0) == 1 &&
              EVP_CipherUpdate(ctx, out, &a, in, static_cast<int>(len)) == 1 &&
              EVP_CipherFinal_ex(ctx, out + a, &b) == 1;
    EVP_CIPHER_CTX_free(ctx);
    return ok && static_cast<size_t>(a + b) == len;
}
}  // namespace vsv3
#endif
