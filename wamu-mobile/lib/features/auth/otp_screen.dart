import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../core/storage/secure_storage.dart';
import '../../core/theme/app_theme.dart';
import 'auth_provider.dart';

/// Destination for the OTP route (email or phone).
class OtpRouteArgs {
  const OtpRouteArgs({this.email, this.phone});

  final String? email;
  final String? phone;

  bool get isEmail => (email ?? '').trim().isNotEmpty;
}

/// OTP verification — code sent to email or phone.
class OtpScreen extends ConsumerStatefulWidget {
  const OtpScreen({super.key, this.email, this.phone});

  final String? email;
  final String? phone;

  @override
  ConsumerState<OtpScreen> createState() => _OtpScreenState();
}

class _OtpScreenState extends ConsumerState<OtpScreen> {
  final _otpController = TextEditingController();
  bool _loading = false;
  late String _email = widget.email?.trim() ?? '';
  late String _phone = widget.phone?.trim() ?? '';

  bool get _isEmail => _email.isNotEmpty;

  String get _destination => _isEmail ? _email : _phone;

  @override
  void initState() {
    super.initState();
    _resolveDestination();
  }

  Future<void> _resolveDestination() async {
    if (_destination.isNotEmpty) return;
    final storage = ref.read(secureStorageProvider);
    if (_email.isEmpty) {
      final savedEmail = await storage.getEmail();
      if (savedEmail != null && savedEmail.isNotEmpty && mounted) {
        setState(() => _email = savedEmail);
        return;
      }
    }
    if (_phone.isEmpty) {
      final savedPhone = await storage.getPhone();
      if (savedPhone != null && savedPhone.isNotEmpty && mounted) {
        setState(() => _phone = savedPhone);
      }
    }
  }

  @override
  void dispose() {
    _otpController.dispose();
    super.dispose();
  }

  Future<void> _verify() async {
    if (_destination.isEmpty) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          content: Text(
            _isEmail
                ? 'Missing email — go back and try again'
                : 'Missing phone number — go back and try again',
          ),
        ),
      );
      return;
    }
    setState(() => _loading = true);
    try {
      final code = _otpController.text.trim();
      if (_isEmail) {
        await ref.read(authProvider.notifier).verifyEmailOtp(_email, code);
      } else {
        await ref.read(authProvider.notifier).verifyOtp(_phone, code);
      }
      if (!mounted) return;
      final auth = ref.read(authProvider);
      if (auth.status == AuthStatus.needsProfile) {
        context.go('/profile-setup');
      } else {
        context.go('/chats');
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('$e'), duration: const Duration(seconds: 8)),
        );
      }
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _resend() async {
    if (_destination.isEmpty) return;
    setState(() => _loading = true);
    try {
      if (_isEmail) {
        await ref.read(authProvider.notifier).requestEmailOtp(_email);
      } else {
        await ref.read(authProvider.notifier).requestOtp(_phone);
      }
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Code sent again')),
        );
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('$e')),
        );
      }
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      appBar: AppBar(
        title: Text(_isEmail ? 'Verify your email' : 'Verify your number'),
      ),
      body: Padding(
        padding: EdgeInsets.all(24),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: [
            Text(
              'Enter the 6-digit code we sent to',
              style: Theme.of(context).textTheme.bodyLarge,
            ),
            SizedBox(height: 6),
            Text(
              _destination.isEmpty ? '…' : _destination,
              style: Theme.of(context).textTheme.titleMedium?.copyWith(
                    color: AppTheme.accentGreen,
                    fontWeight: FontWeight.w700,
                  ),
            ),
            SizedBox(height: 28),
            TextField(
              controller: _otpController,
              keyboardType: TextInputType.number,
              maxLength: 6,
              autofocus: true,
              textAlign: TextAlign.center,
              style: TextStyle(letterSpacing: 8, fontSize: 24, fontWeight: FontWeight.w700),
              decoration: InputDecoration(
                labelText: 'Verification code',
                counterText: '',
              ),
              onSubmitted: (_) => _verify(),
            ),
            SizedBox(height: 12),
            Text(
              'For this trial, enter 123456.',
              style: Theme.of(context).textTheme.bodySmall?.copyWith(
                    color: AppTheme.muted(context),
                  ),
              textAlign: TextAlign.center,
            ),
            const SizedBox(height: 16),
            TextButton(
              onPressed: _loading || _destination.isEmpty ? null : _resend,
              child: const Text('Resend code'),
            ),
            const SizedBox(height: 8),
            ElevatedButton(
              onPressed: _loading ? null : _verify,
              child: _loading
                  ? const SizedBox(
                      height: 22,
                      width: 22,
                      child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                    )
                  : const Text('Verify & continue'),
            ),
          ],
        ),
      ),
    );
  }
}
