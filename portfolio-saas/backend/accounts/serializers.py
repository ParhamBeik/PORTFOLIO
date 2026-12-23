from rest_framework import serializers

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework.exceptions import AuthenticationFailed
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.serializers import TokenRefreshSerializer

from .demo import is_demo
from .models import User


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=True)

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "password",
            "first_name",
            "last_name",
        )
        read_only_fields = ("id",)

    def to_internal_value(self, data):
        """Canonicalise the address BEFORE the field validators run.

        `validate_<field>` is too late: DRF runs a field's own validators --
        `UniqueValidator` among them -- inside `run_validation`, before the
        serializer-level hook. So a signup for `Taken@example.com` against a
        stored `taken@example.com` would clear the uniqueness check, reach
        `create_user`, normalize there, and hit the database constraint as an
        unhandled IntegrityError: a 500 where the member should have been told
        the address is already registered.
        """
        email = (data or {}).get("email")
        if isinstance(email, str):
            data = {**data, "email": User.objects.normalize_email(email)}
        return super().to_internal_value(data)

    def validate_password(self, value):
        # ModelSerializer.create bypasses AUTH_PASSWORD_VALIDATORS, so enforce
        # them here; user attrs let UserAttributeSimilarityValidator compare.
        user = User(
            email=self.initial_data.get("email", ""),
            first_name=self.initial_data.get("first_name", ""),
            last_name=self.initial_data.get("last_name", ""),
        )
        try:
            validate_password(value, user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(list(exc.messages))
        return value

    @transaction.atomic
    def create(self, validated_data):
        email = User.objects.normalize_email(validated_data["email"])
        user = User.objects.create_user(
            email=email,
            password=validated_data["password"],
            first_name=validated_data.get("first_name", ""),
            last_name=validated_data.get("last_name", ""),
            is_active=True,
            email_confirmed_at=None,
        )
        return user


class UserSerializer(serializers.ModelSerializer):
    is_demo = serializers.SerializerMethodField()
    # Empty for a phone-only member: the stored placeholder is not theirs to see.
    email = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "first_name",
            "last_name",
            "role",
            "risk_profile",
            # What the account panel needs to say "member since" and to show
            # whether this person can reach the operator console. Both were
            # already decided server-side and simply never told to the client,
            # so the app could not answer "am I an admin?" from its own UI.
            "date_joined",
            "last_login",
            "is_demo",
            "phone",
        )
        read_only_fields = (
            "id",
            "phone",
            "role",
            "date_joined",
            "last_login",
        )

    def get_email(self, user) -> str:
        return user.email if user.has_email else ""

    def get_is_demo(self, user) -> bool:
        return is_demo(user)


class AdminUserSerializer(serializers.ModelSerializer):
    """The member list as an operator needs to read it.

    Separate from `UserSerializer` on purpose: that one is also the
    `/api/auth/me/` payload, and `is_active` there would be a field every signed
    -in client receives about itself and can do nothing with. This one is only
    ever served behind the role-based admin permission.

    `is_active` is the whole ban mechanism in this codebase -- there is no
    suspension model -- so it is the one writable field.
    """

    accounts_count = serializers.IntegerField(read_only=True)

    class Meta:
        model = User
        fields = (
            "id",
            "email",
            "first_name",
            "last_name",
            "is_active",
            "role",
            "date_joined",
            "last_login",
            "accounts_count",
            "phone",
        )
        read_only_fields = tuple(f for f in fields if f != "is_active")


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(write_only=True, required=True)
    new_password = serializers.CharField(write_only=True, required=True)
    confirm_password = serializers.CharField(write_only=True, required=True)

    def validate_old_password(self, value):
        user = self.context["request"].user
        if not user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate(self, data):
        if data["new_password"] != data["confirm_password"]:
            raise serializers.ValidationError(
                {"confirm_password": ["New passwords do not match."]}
            )
        user = self.context["request"].user
        try:
            validate_password(data["new_password"], user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)})
        return data

    def save(self, **kwargs):
        user = self.context["request"].user
        user.set_password(self.validated_data["new_password"])
        user.save()
        return user


class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True)
    confirm_password = serializers.CharField(write_only=True)

    def validate(self, data):
        if data["new_password"] != data["confirm_password"]:
            raise serializers.ValidationError(
                {"confirm_password": ["New passwords do not match."]}
            )
        user = self.context.get("user")
        try:
            validate_password(data["new_password"], user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)})
        return data


class PasswordAwareTokenRefreshSerializer(TokenRefreshSerializer):
    def validate(self, attrs):
        """Reject a refresh whose user is gone or whose password has changed.

        `super().validate` is inside the guard too, not only the user lookup.
        It re-reads the token and blacklists it on rotation, so it raises a bare
        `TokenError` of its own -- which DRF does not translate and which
        therefore surfaced as a 500 rather than a 401. The window between the
        two reads is small but real: a concurrent refresh of the same token
        blacklists it in between, so the exception fired exactly when two tabs
        restored a session at once.
        """
        try:
            JWTAuthentication().get_user(self.token_class(attrs["refresh"]))
            return super().validate(attrs)
        except TokenError as exc:
            raise AuthenticationFailed("Refresh session is invalid.") from exc
